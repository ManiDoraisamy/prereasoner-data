"""The ONE Prereasoner server. Serves all three inference paths from a single process:

  POST /api/reason    — the own-data reader (engine/knowledge.py KnowledgeReasoner) over the request's tables and
                        what their links reach in the knowledgebase. Firebase auth derives the verified user and
                        the CONVERSATION it owns (engine.conversations); the question runs on its own SQLite
                        database (engine/prepared.py), with live reasoning-trace streaming to RTDB
                        (/runs/{uid}/{jobId}) when RTDB_URL is configured.
  POST /api/knowledge — the same reader under the same auth + conversation + trace contract; both routes share ONE
                        KnowledgeReasoner instance.
  POST /api/dimension — the stateless SQL datatype readout of one table (engine/dimension.py; no Postgres, auth required).
  GET  /api/conversations       — the signed-in user's conversations (drawer list; ownership-scoped).
  GET  /api/conversation?id=…   — one conversation's opening prompt + stored tables + kept turns (re-open).
  GET  /api/conversation/turns?id=… — the turns the server kept for one chat (engine/conversations.py TurnStore), with the
       stored sheets' hash and whether the answer shown is stale.
  POST /api/conversation/turn   — keep one settled turn, or its retry's outcome (the chat service, as a turn settles).
  POST /api/spreadsheet/conversation/{restore,state,clear} — restore one Google Sheet's active sidebar.
  GET  /api/analyses?conversation_id=…[&source_hash=…] — the conversation's engine-owned analysis catalog;
       a named snapshot the conversation no longer stores is refused with 409 and the stored hash.
  GET  /api/analysis?conversation_id=…&analysis_id=…&revision=… — one immutable workbook revision.
  GET  /healthz — liveness (+ model load state); /api/healthz = same (GFE reserves /healthz on run.app).

Request shape for reason/world: {tables:[{name,data}], question, as_of?, jobId?, conversation_id?,
use?:sql|py|both, analysis?:{action,slug,analysis_id?,revision?}, decomposition?} +
header Authorization: Bearer <Firebase ID token>. The response echoes conversation_id. For dimension:
{data, mode:'analyze'}. Non-prod bypass: AUTH_TEST_SUB -> fixed user, skips token verification (test-only).

Run: python -m engine.server
"""
from __future__ import annotations

import datetime
from copy import deepcopy
import hashlib
import os
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from engine import (
    admin,
    config,
    dataset_attestation,
    dataset_semantics,
    master,
    page_token,
    request_timing,
)
from engine.analysis import (
    AnalysisConflict,
    AnalysisError,
    analysis_emitter,
    analysis_input_hash,
    decorate_analysis_response,
)
from engine.auth import _bearer, _verify_principal, is_api_principal
from engine import llm
from engine.changed_rows import held_tables
from engine.config import HOST, PORT
from engine.conversations import (
    TURNS,
    DatasetOpsLimitError,
    NotOwned,
    QuotaExceeded,
    SourceChanged,
    append_dataset_ops,
    begin_analysis,
    cancel_analysis,
    complete_analysis,
    conversation_page,
    delete_conversation,
    fail_analysis,
    get_analysis_revision,
    get_analysis_turn,
    get_conversation,
    keyed_conversation_id,
    keyed_source,
    list_analyses,
    load_dataset_ops,
    resolve_conversation,
    save_state,
    source_snapshot_hash,
    stored_source,
    sync_conversation_source,
)
from engine.dataset_semantics import DatasetOpError
from engine.llm import LLMUnavailable
from engine.numeric import wire_value, json_dumps
from engine.pg import _pg
from engine.provenance import ProvenanceContext
from engine.request_budget import BudgetPolicy, PostgresRequestBudget
from engine.request_limits import (
    JSONBodyError,
    RequestBody,
    RequestGate,
    RequestLease,
    SlidingWindowLimiter,
    body_encoding,
    cors_headers,
    read_json_object,
)
from engine.request_validation import (
    MAX_REQUEST_BYTES,
    MAX_SYNC_BYTES,
    RequestValidationError,
    display_names,
    table_in_view,
    upload_shape_error,
    stored_json,
    validate_base_hash,
    validate_files,
    validate_id,
    validate_reason_request,
    validate_tables,
    validate_import_metadata,
    validate_turn_record,
)
from engine.sheet_sessions import clear_sheet_session, restore_sheet_session, save_sheet_session
from engine.tables import csv_shape, csv_table, normalize_tables, read_csv, sheets_held, table_name
from engine.trace import drain_request, emitter, request_stream, stream_final

# Questions run in parallel on these shared objects: each request's own state is request-local
# (engine/request_state.py), and Cloud Run bounds the requests an instance serves at once (infra/main.tf).
MODEL = None                       # the ONE KnowledgeReasoner, shared by /api/reason and /api/knowledge
DIM_MODEL = None                   # the ONE DimensionModel for /api/dimension
ENRICHMENT = None                  # request-local enrichment; registry activation remains authoritative


def _start_knowledge_warmup():
    """Build the knowledgebase's base image (engine/prepared.py) and load the typed column head and the
    knowledgebase's word vectors (engine/kb_columns.py) before the first question or table needs them, without holding
    up readiness: a request that arrives first reads them."""
    def warm():
        started = time.monotonic()
        try:
            from engine.prepared import knowledge
            knowledge().base()
            print(f"startup phase ready: knowledge base image seconds={time.monotonic() - started:.1f}", flush=True)
            from engine.kb_columns import kb_columns
            kb_columns().warm()
        except Exception as exc:                      # noqa: BLE001
            print(f"knowledge warmup note: {type(exc).__name__}", flush=True)
        else:
            print(f"startup phase ready: knowledge word vectors seconds={time.monotonic() - started:.1f}", flush=True)

    worker = threading.Thread(target=warm, name="knowledge-warmup", daemon=True)
    worker.start()
    return worker


MAX_BODY = MAX_REQUEST_BYTES
MAX_SHEETS = 8
# Parsed uploads by content, so a question over unchanged sheets (sent again or named by hash) is not
# parsed again. Bounded by cells; the least recently used entry goes first.
_PARSED_TABLES: OrderedDict = OrderedDict()
_PARSED_TABLES_LOCK = threading.Lock()
_PARSED_TABLES_MAX_CELLS = 4_000_000
MAX_REFERENCE_ROWS = 5000
MAX_CONVERSE_CHARS = 256 * 1024
MAX_GENERATE_ROWS = 250
MAX_GENERATE_COLS = 32
MAX_GENERATE_CHARS = 256 * 1024
WORLD_RATE = SlidingWindowLimiter(limit=30, window_seconds=60)
# The prefetches an instance reads at once (KnowledgeReasoner.prefetch); one beyond them is not started, and its
# question is read by the request that asks it.
PREFETCHES = threading.BoundedSemaphore(2)


def start_prefetch(tabs, question, conversation, as_of=None, active_sheet=None, use=None) -> bool:
    """Read ``question`` over ``tabs`` in a thread of its own, after the request that sent it was answered; False when
    the instance reads as many already. Its [timing] line is the request's id with ``-prefetch`` after it."""
    if not PREFETCHES.acquire(blocking=False):
        return False
    rid = f"{request_timing.request_id() or uuid.uuid4().hex[:12]}-prefetch"

    def run():
        from engine import request_deadline
        from engine.deterministic.context import analysis_execution_context
        token, deadline = request_timing.begin(rid), request_deadline.begin()
        failed = None
        try:
            with analysis_execution_context(None, conversation, execution_mode=use):
                MODEL.prefetch(tabs, question, as_of=as_of, active_sheet=active_sheet)
        except Exception as error:                   # noqa: BLE001 - the request that asks it reads the question
            failed = type(error).__name__
        finally:
            request_timing.emit("prefetch", error=failed)
            request_deadline.end(deadline)
            request_timing.end(token)
            PREFETCHES.release()

    threading.Thread(target=run, name="prefetch", daemon=True).start()
    return True
# A /api/reason or /api/knowledge request repeated with the jobId of one that already ran is
# answered with that request's response (engine.request_replay.DurableResponseReplay).
from engine.request_replay import DurableResponseReplay, ReplayConflict
WORLD_REPLAY = DurableResponseReplay()
DIM_RATE = SlidingWindowLimiter(limit=60, window_seconds=60)
PAID_LOCAL_GATES = {
    "master_generate": RequestGate(requests=3, window_seconds=60, in_flight=2),
}
PAID_BUDGET = PostgresRequestBudget(_pg, {
    "master_generate": BudgetPolicy(3, 30, 1, 6, user_requests_per_day=30,
                                     global_requests_per_day=300),
})

WORLD_ROUTES = ("/api/reason", "/api/knowledge")
DIM_ROUTE = "/api/dimension"


def sheet_table(sheet, cells=None):
    """The planner table of one uploaded sheet ({"name", "display_name", "data", "import"}): its CSV read once
    (``cells``, read_csv, when read; csv_table), its import record validated against what the CSV holds
    (engine/request_validation.py validate_import_metadata), its grid holding the record's title lines over the header
    and its lines' cell indent (engine/tables.py table_grid), from the same reading, and the name the person gave it
    (``display_name``) where the sheet says it."""
    if cells is None:
        cells = read_csv(sheet["data"])
    table = csv_table(sheet["data"], sheet["name"], cells, imported=lambda columns, rows: validate_import_metadata(
        sheet.get("import"), row_count=rows, column_names=columns if columns else None))
    return {**table, "display_name": sheet["display_name"]} if sheet.get("display_name") else table


def _usable_sheets(sheets):
    """The sheets that hold data, each with the name its person gave it (engine/request_validation.py display_names)."""
    usable = [sheet for sheet in sheets[:MAX_SHEETS] if isinstance(sheet, dict) and (sheet.get("data") or "").strip()]
    return [{**sheet, "display_name": name} for sheet, name in zip(usable, display_names(usable))]


def _sheet_readings(sheets):
    """Each usable sheet's CSV read once (engine/tables.py read_csv), in the usable sheets' order, and the workbook's
    columns and cells counted on those readings (csv_shape) before any row is built: RequestValidationError (413)
    past them (upload_shape_error). _parsed_tables builds the sheets' rows and grids from these readings."""
    usable = _usable_sheets(sheets)
    readings = [read_csv(sheet["data"]) for sheet in usable]
    error = upload_shape_error((sheet["display_name"], *csv_shape(sheet["data"], cells)) for sheet, cells in zip(usable, readings))
    if error:
        raise RequestValidationError(error, 413)
    return readings


def _parsed_tables(sheets, snapshot=None, readings=None):
    """The planner tables of uploaded sheets (csv_table, each with its grid), parsed once per content, as fresh copies:
    the serving path adds dataset-semantics columns to them and appends reference tables to the list. A workbook past
    the cache (_PARSED_TABLES_MAX_CELLS) is kept by no one else: its tables are the request's own, not copied. Each
    sheet's CSV is read once (``readings``, _sheet_readings, when the caller read them), and a workbook past its cells
    or columns is refused (RequestValidationError, 413) before any row is built.

    A stored snapshot is also kept under its ``snapshot`` hash, in its stored order, so a question that
    names it is served without reading its rows again. With no ``sheets``, the snapshot's tables if this
    instance holds them, else None."""
    if sheets is None:
        key = "snapshot:" + snapshot
    else:
        usable = _usable_sheets(sheets)
        key = ("snapshot:" + snapshot if snapshot else
               hashlib.sha256(json_dumps([[sheet["name"], sheet["display_name"], sheet["data"], sheet.get("import")]
                                          for sheet in usable], ensure_ascii=False).encode("utf-8")).hexdigest())
    with _PARSED_TABLES_LOCK:
        cached = _PARSED_TABLES.get(key)
        if cached is not None:
            _PARSED_TABLES.move_to_end(key)
    if cached is None and sheets is None:
        return None
    if cached is None:
        if readings is None:
            readings = _sheet_readings(sheets)
        parsed = tuple(sheet_table(sheet, cells) for sheet, cells in zip(usable, readings))
        cells = sum(len(table["rows"]) * max(1, len(table["columns"])) for table in parsed)
        if cells > _PARSED_TABLES_MAX_CELLS:
            # kept by no one but this request: its own tables, not copies (each row copied held 4.8 million cells'
            # rows twice at once, DataBench test's 068_WorldBank_Awards, 2026-12-21)
            return list(parsed)
        cached = (parsed, cells)
        with _PARSED_TABLES_LOCK:
            _PARSED_TABLES[key] = cached
            while sum(entry[1] for entry in _PARSED_TABLES.values()) > _PARSED_TABLES_MAX_CELLS:
                _PARSED_TABLES.popitem(last=False)
    return [{"name": table["name"], "display_name": table["display_name"], "columns": list(table["columns"]),
             "rows": [list(row) for row in table["rows"]], "grid": table["grid"],
             **({"import": deepcopy(table["import"])} if "import" in table else {})} for table in cached[0]]


def _json_safe(value):
    """Normalize the values PostgreSQL never got a chance to normalize.

    Uploaded cells become `Decimal` in the planner (engine/tables.py:_typed) and return JSON-safe
    through the executor's wire rows (engine.numeric.wire_rows). A SAVED REFERENCE table's cells can reach
    the response without that round trip, and `json.dumps` then raises TypeError — which surfaced as
    a blanket 500 for every request by a user with saved reference data (2026-09-07). `wire_value` is
    the existing exact-scalar contract, so this normalizes rather than invents. The leak is LOGGED so
    the boundary that skipped normalization stays visible instead of being silently papered over.
    """
    if isinstance(value, Decimal):
        print(f"[serialize] decimal reached the response unnormalized ({type(value).__name__})",
              flush=True)
        return wire_value(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        print("[serialize] date reached the response unnormalized", flush=True)
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


class H(BaseHTTPRequestHandler):
    request_body = None                                  # a POST's body (RequestBody), from do_POST on

    def log_message(self, *a):
        pass

    def _cors(self):
        for name, value in cors_headers(self.headers.get("Origin"), config.CORS_ORIGINS):
            self.send_header(name, value)

    def _send(self, code, body, ctype="application/json", retry_after=None):
        self._status = code                              # every exit path, so the timing line reports the outcome
        drain_request()                                  # the trace's queued writes, terminal status included, first
        replay_key, self._replay_key = getattr(self, "_replay_key", None), None
        if replay_key is not None:                       # recorded BEFORE the write: the write is what can be lost
            try:
                WORLD_REPLAY.finish(replay_key, (code, body, ctype, retry_after))
            except Exception as exc:                     # noqa: BLE001
                # The record only serves a repeat of a lost response. Failing to keep it turned a computed
                # answer into a 500 (review, 2026-10-04); a repeat now runs once its lease lapses.
                print(f"replay record not kept: {type(exc).__name__}", flush=True)
        if self.request_body is not None:
            self.request_body.discard()                  # a refusal sent over an unread body is lost with its connection
        b = body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype)
        self._cors()
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Length", str(len(b))); self.end_headers()
        self.wfile.write(b)

    def _read_json(self, max_bytes=MAX_BODY, *, sync=False):
        """Read the shared bounded request shape and send client errors consistently. A sheets upload (``sync``) alone
        may come gzip-compressed, expanded no further than MAX_SYNC_BYTES; any other route refuses an encoded body."""
        try:
            encoding = body_encoding(self.headers, gzip=sync)
            return read_json_object(self.request_body, self.headers.get("Content-Length"), max_bytes, encoding=encoding,
                                    expanded_bytes=MAX_SYNC_BYTES)
        except JSONBodyError as exc:
            self._send(exc.status_code, json_dumps({"error": str(exc)}))
            return None

    def _acquire_paid_budget(self, subject, operation):
        local, retry_after, reason = PAID_LOCAL_GATES[operation].acquire(subject)
        if local is None:
            self._send(429, json_dumps({"error": "request budget exceeded", "reason": reason}),
                       retry_after=retry_after)
            return None
        try:
            distributed, retry_after, reason = PAID_BUDGET.acquire(subject, operation)
        except Exception as exc:                              # accounting must fail closed before paid work
            local.release()
            print(f"paid request budget unavailable: {type(exc).__name__}", flush=True)
            self._send(503, json_dumps({"error": "request budget unavailable"}))
            return None
        if distributed is None:
            local.release()
            self._send(429, json_dumps({"error": "request budget exceeded", "reason": reason}),
                       retry_after=retry_after)
            return None

        def release():
            distributed.release()
            local.release()

        return RequestLease(release)

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.send_header("Content-Length", "0"); self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/")
        # /api/healthz is an alias: Google's front end reserves /healthz on *.run.app
        # domains (answers 404 itself), so external monitors must use the /api/ path.
        if path in ("/healthz", "/api/healthz"):
            self._send(200, json_dumps({"ok": MODEL is not None and DIM_MODEL is not None,
                                        "reason": MODEL is not None, "world": MODEL is not None,
                                        "dimension": DIM_MODEL is not None}))
        elif path == '/api/version':
            from engine.release_identity import release_identity
            from engine.config import DATA_DIR
            self._send(200, json_dumps(release_identity(DATA_DIR / 'build_provenance.json')))
        elif path in ("/api/conversations", "/api/conversation", "/api/conversation/quota", "/api/conversation/turns"):
            self._get_conversations(path, parse_qs(u.query))
        elif path in ("/api/analyses", "/api/analysis"):
            self._get_analyses(path, parse_qs(u.query))
        elif path == "/api/master":
            self._get_master(parse_qs(u.query))
        elif path.startswith("/api/admin/"):
            self._get_admin(path, parse_qs(u.query))
        else:
            self._send(200, "prereasoner engine - POST /api/reason | /api/knowledge {tables, question} + Bearer "
                            "Firebase token; POST /api/dimension {data, mode:'analyze'}",
                       "text/plain; charset=utf-8")

    # ---------------- conversation list / re-open (auth required; ownership-scoped) ----------------
    def _get_conversations(self, path, qs):
        try:
            cid = (qs.get("id") or [""])[0] if path in ("/api/conversation", "/api/conversation/turns") else None
            sub, _uid = _verify_principal(_bearer(self.headers, None), cid)
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if path == '/api/conversation/quota':
                from engine.conversations import conversation_quota
                self._send(200, json_dumps(conversation_quota(sub))); return
            if path == "/api/conversations":
                try:
                    limit = int((qs.get("limit") or ["50"])[0])
                except ValueError:
                    self._send(400, json_dumps({"error": "limit is invalid"})); return
                before = (qs.get("before") or [None])[0]
                try:
                    page = conversation_page(sub, limit, before)
                except ValueError as exc:
                    self._send(400, json_dumps({"error": str(exc)})); return
                self._send(200, json_dumps(page)); return
            try:
                if path == "/api/conversation/turns":
                    self._send(200, json_dumps({"conversation_id": cid, **TURNS.turns(sub, cid)})); return
                self._send(200, json_dumps(get_conversation(sub, cid)))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))   # not yours OR absent
        except Exception as e:                               # noqa: BLE001
            print(f"conversation lookup failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _get_analyses(self, path, qs):
        """List named workbooks or load one exact, ownership-scoped revision."""
        try:
            conversation_id = (qs.get("conversation_id") or [""])[0]
            sub, _uid = _verify_principal(_bearer(self.headers, None), conversation_id)
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if path == "/api/analyses":
                named = (qs.get("source_hash") or [""])[0]
                if named:
                    # The chat names the snapshot its turn asks on, which it may hold from its own cache: a snapshot
                    # replaced since answers 409 here, before the turn reads anything (mcp_server/engine_client.py
                    # call_analysis_catalog).
                    try:
                        stored_source(sub, conversation_id, named, tables=False)
                    except SourceChanged as exc:
                        self._send(409, json_dumps({"error": str(exc), "source_hash": exc.source_hash})); return
                self._send(200, json_dumps({
                    "analyses": list_analyses(sub, conversation_id),
                }, default=_json_safe)); return
            analysis_id = (qs.get("analysis_id") or [""])[0]
            raw_revision = (qs.get("revision") or [None])[0]
            try:
                revision = int(raw_revision) if raw_revision is not None else None
            except (TypeError, ValueError):
                self._send(400, json_dumps({"error": "analysis revision is invalid"})); return
            if revision is not None and not 1 <= revision <= 1_000_000:
                self._send(400, json_dumps({"error": "analysis revision is invalid"})); return
            loaded = get_analysis_revision(
                sub, conversation_id, analysis_id, revision=revision,
            )
            selected_revision = loaded.get("analysis", {}).get("revision")
            if isinstance(selected_revision, int):
                loaded["turn"] = get_analysis_turn(
                    sub, conversation_id, analysis_id, selected_revision,
                )
            self._send(200, json_dumps(loaded, default=_json_safe))
        except NotOwned:
            self._send(404, json_dumps({"error": "analysis not found"}))
        except AnalysisError as exc:
            self._send(404, json_dumps({"error": str(exc)}))
        except Exception as exc:  # noqa: BLE001
            print(f"analysis lookup failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    # ---------------- master data (per-user reference tables; auth required, uid-scoped) ----------------
    def _get_master(self, qs):
        """GET /api/master → the user's master tables (list). GET /api/master?name=X → one table's rows."""
        try:
            sub, _uid = _verify_principal(_bearer(self.headers, None))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            name = (qs.get("name") or [""])[0]
            if name:
                m = master.get_master(sub, name)
                self._send(200 if m else 404, json_dumps(m or {"error": "not found"})); return
            self._send(200, json_dumps({"tables": master.list_master(sub)}))
        except ValueError as e:
            self._send(400, json_dumps({"error": str(e)}))
        except Exception as e:                               # noqa: BLE001
            print(f"master lookup failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_master(self, path):
        """POST /api/master {name, columns, rows} → create-or-replace a master table.
        POST /api/master/delete {name} → drop it. Both uid-scoped to the verified subject."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if path == "/api/master/delete":
                try:
                    self._send(200, json_dumps(master.delete_master(sub, req.get("name", ""))))
                except ValueError as e:
                    self._send(400, json_dumps({"error": str(e)}))
                return
            try:
                out = master.save_master(sub, req.get("name", ""), req.get("columns") or [], req.get("rows") or [])
            except ValueError as e:
                self._send(400, json_dumps({"error": str(e)})); return
            self._send(200, json_dumps(out))
        except Exception as e:                               # noqa: BLE001
            print(f"master write failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_conv_state(self):
        """POST /api/conversation/state {id, state} -> persist the client's renderable snapshot so a reload
        restores the conversation instead of re-running. uid-scoped; `state` is opaque display JSON."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, uid = _verify_principal(_bearer(self.headers, req), req.get("id"))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            try:
                self._send(200, json_dumps(save_state(sub, validate_id(req), req.get("state"))))
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)}))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))
            except QuotaExceeded as exc:
                self._send(413, json_dumps({"error": str(exc)}))
        except Exception as e:                               # noqa: BLE001
            print(f"conversation state failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_conv_turn(self):
        """POST /api/conversation/turn: keep one settled turn of a chat the caller owns, or its retry's outcome
        (engine/conversations.py TurnStore). The chat service calls it with the person's token as each turn of the web
        chat settles, so no turn the server answered rests on the browser saving it."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, req), req.get("id"))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if self._page_alone(_bearer(self.headers, req)):
                return
            try:
                conversation_id, key, turn, retry = validate_turn_record(req)
                if retry is not None:
                    self._send(200, json_dumps(TURNS.record_retry(sub, conversation_id, key, retry)))
                else:
                    self._send(200, json_dumps(TURNS.record(sub, conversation_id, key, turn)))
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)}))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))
            except QuotaExceeded as exc:
                self._send(413, json_dumps({"error": str(exc)}))
        except Exception as exc:  # noqa: BLE001
            print(f"conversation turn failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_conv_sync(self):
        """Sync source data without running analysis.

        Routers can identify a conversation by conversation_key instead of an ID. Compressed
        uploads require a bearer token before decompression. Plain requests may also carry an
        idToken in the body. Validate the workbook limits before persistence, then reuse the
        parsed CSV records for background preparation.

        An API key's chat may send only the rows that changed since, or no table. They are applied to the tables it
        stores (engine/changed_rows.py) and the result is stored on their hash: another request of the chat that stored
        its rows meanwhile is not undone, these rows are applied to its tables too. The reply names each table the chat
        then holds with its data rows (``tables``). A refusal its caller acts on carries a ``code``.
        """
        try:
            signed = None
            try:
                packed = body_encoding(self.headers, gzip=True) == "gzip"
            except JSONBodyError:
                packed = False                  # _read_json refuses the encoding
            if packed:
                signed = _verify_principal(_bearer(self.headers, None))
                if not signed[0]:
                    self._send(401, json_dumps({"error": "sign in required"}))
                    return
            req = self._read_json(sync=True)
            if req is None:
                return
            sub, _uid = signed or _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            try:
                key = req.get("conversation_key")
                if key is not None and not is_api_principal(sub):
                    raise RequestValidationError("a conversation key names an API key's chat")
                files = validate_files(req.get("tables")) if key is not None else []
                changes = key is not None and (not files or any("key" in file for file in files))
                question = req.get("question") or ""
                if not isinstance(question, str):
                    raise RequestValidationError("question must be text")
                stored_json(question, "the question")
                # The page names the stored sheets its copy was edited from: a store moved since answers 409 with its
                # hash, and the page merges its edit into those sheets (workbook-conversations.js syncSheets).
                sheets, base, conversation_id = req.get("tables"), validate_base_hash(req), validate_id(req)
                while True:
                    if changes:
                        stored, base = keyed_source(sub, key)
                        sheets = held_tables(stored, files)
                    tables = validate_tables(sheets)
                    readings = _sheet_readings(tables)
                    try:
                        synced = sync_conversation_source(sub, conversation_id, tables, question[:2000], key=key, base=base)
                        break
                    except SourceChanged:
                        if not changes:
                            raise
                if key is not None:
                    synced["tables"] = [{"name": sheet["display_name"],
                                         "rows": sum(any(cell.strip() for cell in row) for row in cells[1:])}
                                        for sheet, cells in zip(_usable_sheets(tables), readings)]
                # ``names``: the sheets as the store and the engine name them, in the order sent, so the page finds its
                # own among them (web/public/lib/workbook-conversations.js storedName).
                self._send(200, json_dumps({**synced, "names": [table["name"] for table in tables]}))
                if MODEL is not None and tables:
                    # The first question finds its tables prepared (engine/prepared.py), and their rows parsed
                    # under the snapshot it names.
                    from engine.prepared import prepare_sheets_in_background
                    prepare_sheets_in_background(MODEL.qw, _parsed_tables(tables, synced["source_hash"], readings),
                                                 synced["conversation_id"])
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc), **({"code": exc.code} if exc.code else {})}))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))
            except SourceChanged as exc:
                self._send(409, json_dumps({"error": str(exc), "source_hash": exc.source_hash}))
            except QuotaExceeded as exc:
                self._send(413, json_dumps({"error": str(exc)}))
            except ValueError as exc:
                self._send(400, json_dumps({"error": str(exc)}))
        except Exception as exc:  # noqa: BLE001
            print(f"conversation source sync failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_api_question(self):
        """POST /api/usage/question counts one answered question for the calling API key (engine/api_usage.py), or for the
        key of the embedded page whose ``conversation_id`` it names: the chat service calls it once a turn delivers an
        answer, having no database of its own."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, req), req.get("conversation_id"))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if not is_api_principal(sub):
                self._send(403, json_dumps({"error": "only an API key's questions are counted"})); return
            if self._page_alone(_bearer(self.headers, req)):
                return
            from engine.api_usage import count_question
            self._send(200, json_dumps({"questions": count_question(sub)}))
        except Exception as exc:  # noqa: BLE001
            print(f"api question count failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _page_alone(self, token) -> bool:
        """Refuse a page that asks here by itself: its questions go through the chat service, which counts them
        (engine/page_token.py). Returns whether it was."""
        if page_token.asked_by_service(token, self.headers.get(page_token.HEADER)):
            return False
        self._send(403, json_dumps({"error": "a page asks through the chat service"}))
        return True

    def _post_conv_page(self):
        """POST /api/conversation/page {conversation_key} -> {conversation_id, token, expires_at}: the page token
        (engine/page_token.py) that opens the calling API key's chat of that key in the web app's page. 404 where the
        chat holds no table: there is nothing to open yet."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if not is_api_principal(sub):
                self._send(403, json_dumps({"error": "a page is made for an API key's chat"})); return
            try:
                conversation_id = keyed_conversation_id(sub, req.get("conversation_key"))
            except ValueError as exc:
                self._send(400, json_dumps({"error": str(exc)})); return
            if not keyed_source(sub, req["conversation_key"])[0]:
                self._send(404, json_dumps({"error": "this session holds no table: send its tables first",
                                            "code": "session_not_found"})); return
            minted = page_token.mint(_bearer(self.headers, req), conversation_id)
            if minted is None:
                self._send(503, json_dumps({"error": "pages are unavailable on this deployment"})); return
            token, expires_at = minted
            self._send(200, json_dumps({"conversation_id": conversation_id, "token": token, "expires_at": expires_at}))
        except Exception as exc:  # noqa: BLE001
            print(f"conversation page failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_sheet_session(self, path):
        """Restore, save, or explicitly clear one authenticated workbook sidebar session."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            spreadsheet_id = req.get("spreadsheet_id", "")
            host = req.get("host", "sheets")
            try:
                if path.endswith("/restore"):
                    # A script that uploads a sheet once sends no cells: its sidebar compares the sheet's
                    # fingerprint with the one the saved state holds. A script published before sends them.
                    tables = None
                    if req.get("tables") is not None:
                        tables = validate_tables(req.get("tables"))
                        if not tables:
                            raise ValueError("at least one source table is required")
                    result = restore_sheet_session(sub, spreadsheet_id, tables, host=host)
                elif path.endswith("/state"):
                    result = save_sheet_session(
                        sub, spreadsheet_id, req.get("conversation_id", ""), req.get("state"), host=host,
                    )
                else:
                    result = clear_sheet_session(sub, spreadsheet_id, host=host)
                self._send(200, json_dumps(result))
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)}))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))
            except QuotaExceeded as exc:
                self._send(413, json_dumps({"error": str(exc)}))
            except ValueError as exc:
                self._send(400, json_dumps({"error": str(exc)}))
        except Exception as exc:  # noqa: BLE001
            print(f"spreadsheet session failed: {type(exc).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_conv_delete(self):
        """POST /api/conversation/delete {id} -> drop one conversation the caller owns. "Clear all" in the web app
        deletes them with this call, one at a time (web/public/lib/workbook-conversations.js)."""
        try:
            req = self._read_json()
            if req is None:
                return
            sub, uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            try:
                self._send(200, json_dumps(
                    delete_conversation(sub, validate_id(req), rtdb_uid=uid)
                ))
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)}))
            except NotOwned:
                self._send(404, json_dumps({"error": "conversation not found"}))
        except Exception as e:                               # noqa: BLE001
            print(f"conversation delete failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def do_POST(self):
        self.request_body = RequestBody(self.rfile, self.headers.get("Content-Length"))
        path = self.path.rstrip("/")
        if path in WORLD_ROUTES:
            self._post_world()
        elif path == DIM_ROUTE:
            self._post_dimension()
        elif path == "/api/converse":
            self._post_converse()
        elif path == "/api/master/generate":
            self._post_master_generate()
        elif path in ("/api/master", "/api/master/delete"):
            self._post_master(path)
        elif path == "/api/conversation/delete":
            self._post_conv_delete()
        elif path == "/api/conversation/state":
            self._post_conv_state()
        elif path == "/api/conversation/turn":
            self._post_conv_turn()
        elif path == "/api/conversation/sync":
            self._post_conv_sync()
        elif path == "/api/conversation/page":
            self._post_conv_page()
        elif path == "/api/usage/question":
            self._post_api_question()
        elif path in (
            "/api/spreadsheet/conversation/restore",
            "/api/spreadsheet/conversation/state",
            "/api/spreadsheet/conversation/clear",
        ):
            self._post_sheet_session(path)
        elif path == "/api/admin/delete":
            self._post_admin_delete()
        else:
            self._send(404, json_dumps({"error": "POST /api/reason | /api/knowledge | /api/dimension"}))

    # ---------------- admin dashboard (email-allowlisted; reads via GET, deletes via POST) ----------------
    def _require_admin(self, body=None):
        who = admin.verify_admin(_bearer(self.headers, body))
        if not who:
            self._send(403, json_dumps({"error": "admin only"}))
        return who

    def _get_admin(self, path, qs):
        try:
            if not self._require_admin():
                return
            if path.rstrip("/") == "/api/admin/users":
                self._send(200, json_dumps({"users": admin.list_users()}))
            elif path.rstrip("/") == "/api/admin/conversations":
                self._send(200, json_dumps({"conversations": admin.list_conversations((qs.get("user") or [None])[0])}))
            elif path.rstrip("/") == "/api/admin/orphans":
                self._send(200, json_dumps({"orphans": admin.list_orphans()}))
            else:
                self._send(404, json_dumps({"error": "GET /api/admin/users | conversations[?user=] | orphans"}))
        except Exception as e:                               # noqa: BLE001
            print(f"admin read failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    def _post_admin_delete(self):
        try:
            req = self._read_json()
            if req is None:
                return
            if not self._require_admin(req):
                return
            target = req.get("target")
            if target == "conversation":
                out = admin.delete_conversation(validate_id(req))
            elif target == "user":
                out = admin.delete_user(validate_id(req), also_auth=bool(req.get("also_auth")))
            elif target == "orphans":
                out = admin.delete_orphans()
            else:
                self._send(400, json_dumps({"error": "target must be conversation | user | orphans"})); return
            self._send(200, json_dumps({"ok": True, **out}))
        except RequestValidationError as exc:
            self._send(exc.status_code, json_dumps({"error": str(exc)}))
        except Exception as e:                               # noqa: BLE001
            print(f"admin delete failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    # ---------------- /api/converse (shared deterministic renderer for the /reason rail) ----------------
    def _post_converse(self):
        """Compatibility endpoint for deterministic result and clarification rendering."""
        try:
            req = self._read_json(MAX_CONVERSE_CHARS)
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            from engine.answer_presentation import terminal_reply
            shaped = _converse_facts(req)
            if shaped is None:
                self._send(400, json_dumps({"error": "answer, clarify, error, calculations or unit has the wrong shape"}))
                return
            text = terminal_reply(shaped)
            self._send(200, json_dumps({"reply": text}))
        except Exception as e:                               # noqa: BLE001
            print(f"/api/converse failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    # ---------------- /api/master/generate (Gemini fills a reference table) ----------------
    def _post_master_generate(self):
        """POST /api/master/generate {name, columns, rows, instruction?, jobId?} → Gemini fills the reference
        table's attribute columns for each entity (col 0), preserving already-filled cells, and returns
        {columns, rows}. The Gemini fill can exceed the ~60s Firebase-proxy timeout (cold start + generation),
        so — exactly like the reasoning routes — the result is ALSO streamed to RTDB (/runs/{uid}/{jobId}):
        the browser reads it there even when the POST response is lost to the proxy. Gemini being unavailable
        or failing degrades to a clear 503 (+ an RTDB error) so the popup re-enables."""
        emit = None
        try:
            req = self._read_json(MAX_GENERATE_CHARS)
            if req is None:
                return
            sub, uid = _verify_principal(_bearer(self.headers, req))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            if not llm.available():
                self._send(503, json_dumps({
                    "error": "assistant processing is unavailable for this request"
                })); return
            columns, rows = req.get("columns") or [], req.get("rows") or []
            if not isinstance(columns, list) or not isinstance(rows, list):
                self._send(400, json_dumps({"error": "columns and rows must be arrays"})); return
            if (
                not columns
                or any(not isinstance(column, str) or not column.strip() for column in columns)
                or any(not isinstance(row, list) or len(row) > len(columns) for row in rows)
            ):
                self._send(400, json_dumps({"error": "generation table shape is invalid"})); return
            if not isinstance(req.get("instruction") or "", str):       # answered 503, as if the model had failed
                self._send(400, json_dumps({"error": "instruction must be text"})); return
            if len(columns) > MAX_GENERATE_COLS or len(rows) > MAX_GENERATE_ROWS:
                self._send(413, json_dumps({"error": f"a table to fill may hold {MAX_GENERATE_ROWS} rows and "
                                                     f"{MAX_GENERATE_COLS} columns at most"})); return
            generation_chars = len(json_dumps({
                "name": req.get("name"), "columns": columns, "rows": rows,
                "instruction": req.get("instruction"),
            }, ensure_ascii=False))
            if generation_chars > MAX_GENERATE_CHARS:
                self._send(413, json_dumps({"error": "this table holds too much text to fill"})); return
            lease = self._acquire_paid_budget(sub, "master_generate")
            if lease is None:
                return
            emit = emitter(uid, req.get("jobId"))            # no-op if RTDB/jobId absent; else streams past the 60s proxy
            emit("status", "running")
            from engine import reference_generation
            try:
                with lease:
                    out = reference_generation.generate_master(req.get("name", "reference"), columns, rows,
                                                   instruction=req.get("instruction"), emit=emit)
            except Exception as e:                           # noqa: BLE001 — Gemini unavailable: let the client re-enable
                print(f"/api/master/generate degraded (503): {type(e).__name__}", flush=True)
                emit("error", "generate unavailable"); emit("status", "error")
                self._send(503, json_dumps({"error": "generate unavailable"})); return
            emit("result", out); emit("status", "done")      # terminal state -> RTDB (decoupled from this response)
            self._send(200, json_dumps(out))
        except Exception as e:                               # noqa: BLE001
            if emit is not None:
                try: emit("error", "internal server error"); emit("status", "error")
                except Exception: pass                       # noqa: BLE001 — streaming is best-effort
            print(f"/api/master/generate failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))

    # ---------------- /api/reason + /api/knowledge (Firebase auth + RTDB trace stream) ----------------
    def _post_world(self):
        emit = None                                          # so the except can stream a terminal error to RTDB
        analysis = None
        analysis_user = None
        analysis_conversation = None

        def discard_analysis():
            nonlocal analysis
            if analysis is None or not analysis_user or not analysis_conversation:
                return
            pending = analysis
            analysis = None
            try:
                fail_analysis(analysis_user, analysis_conversation, pending)
            except Exception as cleanup_error:               # noqa: BLE001 - preserve the original outcome
                print(f"analysis cleanup failed: {type(cleanup_error).__name__}", flush=True)
        # ONE timing scope per request, closed in the finally so a 4xx/5xx is measured like a 200.
        # The id comes from the caller when the orchestrator supplies one, so a chat turn's engine
        # calls can be correlated with the turn that issued them across the two services.
        timing_token = request_timing.begin(self.headers.get("X-Request-Id") or uuid.uuid4().hex[:12])
        from engine import request_deadline
        deadline_token = request_deadline.begin()
        try:
            req = self._read_json()
            if req is None:
                return
            try:
                req = validate_reason_request(req)
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            if not self.headers.get("X-Request-Id"):
                request_timing.set_request_id(req.get("jobId"))   # jobId already ties a call to its chat turn
            token = _bearer(self.headers, req)
            sub, uid = _verify_principal(token, req.get("conversation_id"))   # sub = VERIFIED user id (auth); uid = RTDB /runs key
            if not sub:
                self._send(401, json_dumps({"error": "sign in required (no valid Google token)"}))
                return
            if self._page_alone(token):
                return
            snapshot = req.get("source_hash")
            if not snapshot and page_token.is_page_token(token):
                # The tables of an embedded page's chat are its API key's to send: a page only asks over them.
                self._send(400, json_dumps({"error": "a page asks over the sheets its chat holds"})); return
            if snapshot:
                # A question that names stored sheets (upload once) is checked before it claims its jobId:
                # a replaced snapshot answers 409, and the client's one re-send, with the new hash under the
                # same jobId, would otherwise meet a recorded 409 for a different input.
                try:
                    stored_source(sub, req["conversation_id"], snapshot, tables=False)
                except NotOwned:
                    self._send(404, json_dumps({"error": "conversation not found"})); return
                except SourceChanged as exc:
                    self._send(409, json_dumps({"error": str(exc), "source_hash": exc.source_hash})); return
            if req.get("jobId"):
                # The chat service repeats a request whose response it lost, with the same jobId.
                # The question runs once: a repeat gets the first request's response, waiting for
                # it while it runs.
                replay_key = (self.path.rstrip("/"), sub, req["jobId"])
                waited = time.perf_counter()
                import hashlib
                fingerprint = hashlib.sha256(json_dumps(req, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                                             .encode("utf-8")).hexdigest()
                try:
                    owner, replayed = WORLD_REPLAY.claim(replay_key, fingerprint)
                except ReplayConflict as exc:
                    self._send(409, json_dumps({"error": str(exc)})); return
                if not owner:
                    request_timing.mark("replayed", time.perf_counter() - waited)
                    if replayed is None:
                        self._send(503, json_dumps({"error": "Engine is busy; retry shortly", "retryable": True}))
                    else:
                        self._send(*replayed)
                    return
                self._replay_key = replay_key
            allowed, retry_after = WORLD_RATE.allow(sub or self.client_address[0])
            if not allowed:
                self._send(429, json_dumps({"error": "request rate limit exceeded"}), retry_after=retry_after)
                return
            sheets = req["tables"]
            source_sheets, tabs = None, None
            if snapshot:
                # The question names its conversation's stored sheets instead of carrying them: a
                # client uploads once per change (/api/conversation/sync, 2026-10-02). Ownership and
                # the snapshot were checked above; the rows are read only when this instance has not
                # parsed that snapshot.
                tabs = _parsed_tables(None, snapshot)
                if tabs is None:
                    try:
                        sheets = stored_source(sub, req["conversation_id"], snapshot)
                    except NotOwned:
                        self._send(404, json_dumps({"error": "conversation not found"})); return
                    except SourceChanged as exc:
                        self._send(409, json_dumps({"error": str(exc), "source_hash": exc.source_hash})); return
            if tabs is not None:
                pass                                         # the snapshot, parsed already
            elif sheets:
                source_sheets = sheets
                try:
                    tabs = _parsed_tables(sheets, snapshot)
                except RequestValidationError as exc:
                    self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            else:
                data = req["data"]
                if not data.strip():
                    self._send(200, json_dumps({"error": "no CSV (need {tables:[…], question})"})); return
                source_sheets = [{"name": req["table"], "display_name": req["display_name"], "data": data}]
                try:
                    tabs = _parsed_tables(source_sheets)
                except RequestValidationError as exc:
                    self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            if not tabs:
                self._send(200, json_dumps({"error": "no CSV rows"})); return
            uploaded_count = len(tabs)
            active = table_in_view(tabs, req["active_sheet"])
            # A question belongs to a CONVERSATION, not the user. A client-supplied conversation id
            # is honored ONLY after the ownership check (chat.user_conversation); otherwise a new
            # conversation is minted for the verified user. No conversation id reaches its stored
            # records without passing through this authorization (no IDOR).
            try:
                # Sheets a question names by their hash are the store's own: written back, they undid the rows
                # another request of the conversation had synced while this one read them.
                conv = resolve_conversation(
                    sub, req.get("conversation_id"), req.get("question", ""), None if snapshot else source_sheets,
                )
            except RequestValidationError as exc:        # a sheet holds what the store cannot keep (stored_json)
                self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            except NotOwned:
                # 404 (not 403) to match GET /api/conversation — "not yours" and "absent" look identical (no enumeration).
                self._send(404, json_dumps({"error": "conversation not found"})); return
            except QuotaExceeded as exc:
                self._send(429, json_dumps({"error": str(exc)}), retry_after=60); return
            analysis_spec = req.get("analysis")
            if analysis_spec and analysis_spec["action"] == "inspect":
                try:
                    loaded = get_analysis_revision(
                        sub, conv, analysis_spec["analysis_id"], analysis_spec.get("revision"),
                    )
                except (NotOwned, AnalysisError):
                    self._send(404, json_dumps({"error": "analysis not found"})); return
                res = dict(loaded["response"])
                res["conversation_id"] = conv
                emit = emitter(uid, req.get("jobId"))
                emit("conversation_id", conv)
                emit("analysis", loaded["analysis"])
                for index, view in enumerate(res.get("views") or ()):
                    emit(f"views/{index}", view)
                stream_final(emit, res)
                self._send(200, json_dumps(res, default=_json_safe)); return
            references = master.relevant_tables(
                sub, tabs, MAX_SHEETS - len(tabs), MAX_REFERENCE_ROWS,
            )
            tabs.extend(references["tables"])
            reference_count = len(references["tables"])
            enrichment = None
            if ENRICHMENT is not None:
                from engine.enrichment.runtime import table_versions
                enrichment = ENRICHMENT.prepare(
                    tabs, req.get("question", ""), as_of=req.get("as_of"),
                    private_reference_versions=table_versions(references["tables"]),
                    table_budget=max(0, MAX_SHEETS - len(tabs)), row_budget=MAX_REFERENCE_ROWS,
                )
                if enrichment.used:
                    tabs = list(enrichment.tables)
            # DATASET SEMANTICS (engine/dataset_semantics.py): validate any incoming ops against the
            # UPLOADED tables, append them to the conversation's log, replay the full log into
            # effective metadata, and apply it (a currency claim synthesizes the code column the FX
            # machinery already consumes). Runs AFTER conversation authorization — ops persist only
            # on a conversation the caller owns — and BEFORE provenance/serve so the synthesized
            # column flows through the one existing conversion path. A bad op is a CLARIFY, never a
            # silent application and never a 500.
            semantics = []
            try:
                raw_ops = req.get("dataset_ops")
                # Keyed by the verified Firebase UID: the chat service signs with it because it cannot
                # resolve `sub`, the storage principal, which lives in Postgres (engine.auth).
                attested = (not raw_ops or dataset_attestation.verify(
                    uid, raw_ops, self.headers.get(dataset_attestation.HEADER)))
                incoming = dataset_semantics.validate_ops(
                    raw_ops, tabs[:uploaded_count], attested=attested)
                if incoming:
                    ops_log = append_dataset_ops(conv, incoming)
                else:
                    ops_log = load_dataset_ops(conv) if req.get("conversation_id") else []
                # Apply only to the uploaded prefix. Saved/published reference tables are separate
                # trust domains even if a name collision somehow reaches this point; the mutated
                # upload dictionaries remain the same objects used by the full working table list.
                semantics = dataset_semantics.apply(tabs[:uploaded_count], ops_log)
            except (DatasetOpError, DatasetOpsLimitError) as exc:
                res = {"question": req.get("question", ""), "clarify": True, "reason": str(exc),
                       "conversation_id": conv,
                       "model": "engine - dataset semantics (op rejected)"}
                if isinstance(exc, DatasetOpError):
                    # The op names a table or column the upload lacks, or breaks the grammar: the
                    # orchestrator's model can correct it (one bounded repair) instead of the
                    # validation sentence becoming the user's reply.
                    res["dataset_ops_rejected"] = True
                emit = emitter(uid, req.get("jobId"))
                stream_final(emit, res)
                self._send(200, json_dumps(res)); return
            if req["describe"]:
                # What the sheets hold, for a message that asks about the sheets themselves (orchestrator.py's
                # prereasoner_sheets): the workbook a question over them reads, told and not asked.
                with request_timing.span("serve"):
                    held = sheets_held(tabs, uploaded_count, conv)
                self._send(200, json_dumps({"sheets": held, "conversation_id": conv,
                                            "source_hash": snapshot or source_snapshot_hash(source_sheets)})); return
            if req["prefetch"]:
                # The typed question, read ahead of the chat model's query in the same words (KnowledgeReasoner.prefetch):
                # answered at once and read in the background. Not where the enrichment states keys: its question is read
                # on another path.
                started = (not (enrichment is not None and enrichment.used)
                           and start_prefetch(tabs, req["question"], conv, req.get("as_of"), active, req.get("use")))
                self._send(202, json_dumps({"prefetch": started})); return
            provenance_context = ProvenanceContext(
                tabs, uploaded_count=uploaded_count, reference_count=reference_count,
                enrichment=enrichment, dataset_semantics=semantics,
            )
            emit = provenance_context.wrap_emitter(emitter(uid, req.get("jobId")))
            decomposed = False
            if analysis_spec:
                try:
                    analysis = begin_analysis(
                        sub, conv, analysis_spec, req.get("question", ""),
                        request_input_hash=analysis_input_hash(
                            normalize_tables(tabs),
                            explicit_fks=(enrichment.explicit_fks
                                          if enrichment is not None and enrichment.used else ()),
                            dataset_semantics=semantics,
                        ),
                        request_source_hash=snapshot or source_snapshot_hash(source_sheets),
                    )
                except QuotaExceeded as exc:
                    self._send(429, json_dumps({"error": str(exc)}), retry_after=60); return
                except AnalysisConflict as exc:
                    self._send(409, json_dumps({"error": str(exc)})); return
                except NotOwned:
                    self._send(404, json_dumps({"error": "analysis not found"})); return
                except AnalysisError as exc:
                    self._send(400, json_dumps({"error": str(exc)})); return
                # The server's own: a long question revising a decomposed analysis is decomposed again.
                decomposed = bool(analysis.pop("decomposed", False))
                analysis_user = sub
                analysis_conversation = conv
                emit = analysis_emitter(emit, analysis)
                emit("analysis", analysis)
            emit("conversation_id", conv)                    # stream it EARLY so the browser gets it even if the HTTP body is lost to a proxy timeout
            emit("status", "running")
            with request_stream(emit):                       # so the DEEP bridge build streams the cell→qid lookup live
                serve_kwargs = {"emit": emit}
                if req.get("decomposition") is not None:
                    serve_kwargs["decomposition"] = req["decomposition"]
                if enrichment is not None and enrichment.used:
                    serve_kwargs["explicit_fks"] = enrichment.explicit_fks
                from engine.deterministic.context import (
                    analysis_execution_context, enforce_execution_response,
                )
                with analysis_execution_context(
                    analysis, conv, execution_mode=req.get("use"), decomposed=decomposed,
                ), request_timing.span("serve"):
                    if req.get("retry"):
                        # An answer's retry (engine/retry.py): the retry's written query answers it. A client sends
                        # it for the person, or by itself for an answer served very likely wrong.
                        res = MODEL.retry(tabs, req.get("question", ""), active_sheet=active, as_of=req.get("as_of"),
                                          explicit_fks=serve_kwargs.get("explicit_fks", ()))
                    else:
                        res = MODEL.serve(
                            tabs, req.get("question", ""), conv, req.get("as_of"),
                            dataset_semantics=semantics, active_sheet=active,
                            **serve_kwargs
                        )
                    res = enforce_execution_response(res, req.get("use"))
                # Python-by-default retreating to SQL must not be silent. Carry only the
                # exception CLASS onto the request's one timing line; the rest of the
                # reason can quote user data and stays in the response envelope.
                reason = ((res or {}).get("execution") or {}).get("fallback_reason") \
                    if isinstance(res, dict) else None
                if reason:
                    self._py_fallback = str(reason).split(":", 1)[0].strip()
                if isinstance(res, dict) and res.get("deterministic"):
                    for index, view in enumerate(res.get("views") or ()):
                        emit(f"views/{index}", view)
            res = provenance_context.decorate_response(res)
            if isinstance(res, dict):
                res["conversation_id"] = conv                # so the browser persists it for follow-up turns
                # The snapshot this answer read: a later question names it instead of sending the sheets.
                res["source_hash"] = snapshot or source_snapshot_hash(source_sheets)
            # Include an empty effective list after a clear: [] is the authoritative state that tells
            # the browser to remove a previously rendered conversation-metadata badge.
            if isinstance(res, dict) and (incoming or ops_log):
                res["dataset_semantics"] = semantics         # the UI badge + audit surface
                emit("dataset_semantics", semantics)
            if references["warnings"] and isinstance(res, dict):
                res.setdefault("warnings", []).extend(references["warnings"])
            if enrichment is not None and isinstance(res, dict):
                if enrichment.used:
                    provenance = res.get("provenance")
                    if not isinstance(provenance, dict):
                        provenance = {"world": provenance} if provenance is not None else {}
                    provenance["enrichment"] = enrichment.provenance()
                    res["provenance"] = provenance
                if enrichment.warnings:
                    res.setdefault("warnings", []).extend(enrichment.warnings)
            if analysis is not None:
                if isinstance(res, dict):
                    # The version of the sheets this request read (begin_analysis read it with the source hash the
                    # request named, under the conversation's lock): an answer carries it whether or not its workbook
                    # is saved, and so does a retry that found the sheets cannot answer; its kept turn decides on it
                    # whether the answer is stale (engine/conversations.py _answer_stale).
                    res["dataset_version"] = analysis["dataset_version"]
                if isinstance(res, dict) and res.get("result") is not None \
                        and not res.get("clarify") and not res.get("error"):
                    res = decorate_analysis_response(res, analysis)
                    try:
                        snapshot = complete_analysis(sub, conv, analysis, req.get("question", ""), res)
                    except QuotaExceeded as exc:
                        discard_analysis()
                        # The calculation is valid even if its durable workbook cannot
                        # be saved. Keep the answer usable and disclose the save failure.
                        res.pop('analysis', None)
                        res['persistence'] = {'status': 'unsaved', 'reason': str(exc)}
                        res.setdefault('warnings', []).append(str(exc) + '; this answer is not saved.')
                        snapshot = None
                    except (AnalysisConflict, NotOwned):
                        discard_analysis()
                        emit("error", "analysis changed while the answer was running; please retry")
                        emit("status", "error")
                        self._send(409, json_dumps({
                            "error": "analysis changed while the answer was running; please retry",
                        })); return
                    if snapshot is not None:
                        res["analysis"] = snapshot["analysis"]
                        emit("analysis", snapshot["analysis"])
                    analysis = None                         # committed; the exception path must not fail it
                else:
                    if isinstance(res, dict) and res.get("decomposition_required"):
                        # The probe produced no executable workbook. Cancel its empty
                        # reservation so the retry remains the next visible revision.
                        pending = analysis
                        analysis = None
                        cancel_analysis(sub, conv, pending)
                    else:
                        discard_analysis()
            stream_final(emit, res)                          # terminal state -> RTDB (decoupled from this response)
            self._send(200, json_dumps(res, default=_json_safe))
        except request_deadline.RequestTimedOut as exc:
            cleanup_token = request_deadline.begin(request_deadline.CLEANUP_SECONDS)
            try:
                discard_analysis()
            finally:
                request_deadline.end(cleanup_token)
            if emit is not None:
                emit("error", str(exc)); emit("status", "error")
            self._send(503, json_dumps({"error": str(exc), "retryable": True}))
        except LLMUnavailable as exc:
            # A Decisions call the own-data path reads every question through failed (engine/llm.py): the question
            # is not answered from a reading the API did not make, and asked again it may be.
            discard_analysis()
            if emit is not None:
                emit("error", "the question could not be read right now"); emit("status", "error")
            print(f"world request failed: LLMUnavailable ({exc})", flush=True)
            self._send(503, json_dumps({"error": "the question could not be read right now", "retryable": True}))
        except Exception as e:                           # noqa: BLE001
            discard_analysis()
            if emit is not None:                         # don't leave the client stuck on 'running' — stream the error
                try:
                    emit("error", "internal server error"); emit("status", "error")
                except Exception:                        # noqa: BLE001
                    pass
            # WHERE it failed, not just the exception class. `world request failed: TypeError` with
            # no location cost a full reproduction cycle against production on 2026-09-07. The frame
            # list is code positions only — no cell values, question text, or exception message, so
            # this stays inside the "never log user data" rule the timing line follows.
            frames = " <- ".join(
                f"{os.path.basename(f.filename)}:{f.lineno}:{f.name}"
                for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
            print(f"world request failed: {type(e).__name__} at {frames}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))
        finally:
            replay_key, self._replay_key = getattr(self, "_replay_key", None), None
            if replay_key is not None:                   # ended without a response: the next request with the id runs
                WORLD_REPLAY.release(replay_key)
            request_timing.emit("reason", status=getattr(self, "_status", None),
                                py_fallback=getattr(self, "_py_fallback", None))
            request_timing.end(timing_token)
            request_deadline.end(deadline_token)

    # ---------------- /api/dimension (stateless, authenticated) ----------------
    def _post_dimension(self):
        try:
            req = self._read_json()
            if req is None:
                return
            sub, _uid = _verify_principal(_bearer(self.headers, None))
            if not sub:
                self._send(401, json_dumps({"error": "sign in required"})); return
            allowed, retry_after = DIM_RATE.allow(sub or self.client_address[0])
            if not allowed:
                self._send(429, json_dumps({"error": "request rate limit exceeded"}), retry_after=retry_after)
                return
            data = req.get("data", "")
            if not isinstance(data, str):
                self._send(400, json_dumps({"error": "CSV data must be text"})); return
            if not data.strip():
                self._send(400, json_dumps({"error": "no CSV (need {data, mode:'analyze'})"})); return
            name = table_name(req.get("table", "data"), 0)
            try:                                             # counted on its CSV before any row is built
                cells, = _sheet_readings([{"name": name, "data": data}])
            except RequestValidationError as exc:
                self._send(exc.status_code, json_dumps({"error": str(exc)})); return
            tbl = csv_table(data, name, cells)
            res = DIM_MODEL.analyze(tbl)                     # runs beside questions on the shared knowledgebase readers
            self._send(200, json_dumps(res))
        except Exception as e:                               # noqa: BLE001
            print(f"dimension request failed: {type(e).__name__}", flush=True)
            self._send(500, json_dumps({"error": "internal server error"}))


def _converse_facts(req):
    """The /api/converse body as the renderer's facts, or None when a field has the wrong shape: a
    clarify of `true`, an answer of "42" or a row of 5 raised inside the renderer as a 500."""
    answer, clarify, error = req.get('answer'), req.get('clarify'), req.get('error')
    calculations, unit = req.get('calculations') or [], req.get('unit')
    rows = answer.get('rows') or [] if isinstance(answer, dict) else []
    columns = answer.get('columns') or [] if isinstance(answer, dict) else []
    if ((answer is not None and not (isinstance(answer, dict) and isinstance(rows, list)
                                     and all(isinstance(row, list) for row in rows)
                                     and isinstance(columns, list)))
            or (clarify is not None and not isinstance(clarify, dict))
            or (error is not None and not isinstance(error, str))
            or not isinstance(calculations, list)
            or not all(held is None or isinstance(held, str) for held in (unit if isinstance(unit, list) else [unit]))):
        return None
    return {'status': 'answered' if answer is not None else 'error' if error else 'clarify',
            'answer': answer, 'clarify': clarify, 'error': error, 'calculations': calculations,
            'unit': unit}


def require_current_schema():
    """Refuse to serve a database that lacks a migration this code needs: the revision never becomes
    ready, so Cloud Run keeps traffic on the previous one. An image needing chat migration 11 served a
    database at 10, and every chat question failed for ten hours (2026-10-04). The deployment opts in
    (REQUIRE_CURRENT_SCHEMA=1, infra `require_current_schema`); an install that bootstraps its database
    after the first deploy cannot."""
    from db.sync.app_migrations import pending_migrations
    from engine.pg import _pg
    conn = _pg()
    try:
        pending = pending_migrations(conn)
    finally:
        conn.close()
    if pending:
        print("startup refused: database migrations pending: " + ", ".join(pending), flush=True)
        raise RuntimeError("database migrations pending")


def main():
    global MODEL, DIM_MODEL, ENRICHMENT
    from engine.dimension import DimensionModel
    from engine.knowledge import KnowledgeReasoner
    def startup_phase(name, fn):
        started = time.monotonic()
        print(f"startup phase start: {name}", flush=True)
        try:
            value = fn()
        except Exception as exc:
            print(f"startup phase failed: {name} ({type(exc).__name__})", flush=True)
            raise
        print(f"startup phase ready: {name} seconds={time.monotonic() - started:.1f}", flush=True)
        return value

    if os.environ.get("REQUIRE_CURRENT_SCHEMA") == "1":
        startup_phase("database schema", require_current_schema)   # first: a stale database fails fast
    # An answer's mark is a formula fitted on one Decisions model's probabilities (engine/program/mark.py). An instance
    # that asks another model never serves: it fails here, before its models load.
    from engine.program.mark import mark_formula
    startup_phase("mark formula", mark_formula)
    # The stock reading's vectors (engine/program/stock.py): Gemini's embeddings, or bge-m3 in process where the deploy
    # chooses it (VECTORS=bge-m3). A model in process runs its forward passes on the model worker (engine/compute.py)
    # with as many threads as the instance has CPUs: the vCPUs the deploy states, else its cgroup quota, which the
    # machine's CPU count torch reads by default can exceed.
    from engine.program.stock import stock_reader
    if stock_reader().source.local:
        import torch
        from engine.compute import cpu_threads
        torch.set_num_threads(cpu_threads())
        print(f"startup model threads={torch.get_num_threads()} cpu_count={os.cpu_count()}", flush=True)
    MODEL = startup_phase("reasoner", KnowledgeReasoner)
    from engine.enrichment import (
        EnrichmentRuntime,
        SnapshotStore,
        deployment_dataset_allowlist,
    )
    from engine.pg import _pg
    ENRICHMENT = startup_phase("enrichment runtime", lambda: EnrichmentRuntime(
        SnapshotStore(_pg),
        enabled_datasets=deployment_dataset_allowlist(os.environ.get("ENRICHMENT_ACTIVE_DATASETS")),
    ))
    DIM_MODEL = DimensionModel()
    # The Decisions path reads every own-data question with the stock reading (engine/program/stock.py). With bge-m3 in
    # process, loaded on the first question it would hold that question for its load, so an instance is ready only
    # with it, its weights in the process's own memory and its first encoding done (StockReader.warm); Gemini's
    # vectors need no warming.
    startup_phase("stock reader", lambda: stock_reader().warm())
    _start_knowledge_warmup()
    print(f"engine ready: http://{HOST}:{PORT}  (POST /api/reason /api/knowledge /api/dimension)", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
