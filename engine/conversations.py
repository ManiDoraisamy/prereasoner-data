"""conversations.py — conversation identity + the `chat` metadata schema.

The base schema is created by ``db/init.sql`` and upgraded by the privileged
``python -m db.sync.app_migrations`` command. Request handling only performs the
authorized DML below; it never creates or alters shared application tables.

The Postgres WORKING schema for a run is the CONVERSATION id (not the user), so its uploaded tables
and world bridges are isolated and archivable. Named derivation responses live in `chat.analysis_revision`
because they are immutable application metadata, not executable database views.

Security (the load-bearing part): the working schema is NEVER taken from the client on trust.
The user id comes from the verified Firebase token (engine.auth); a conversation id from the
client is ACCEPTED only after we confirm, in `chat.user_conversation`, that it belongs to that
user. Passing another user's conversation id fails the ownership check (no IDOR). A brand-new
conversation id is minted server-side.

The `chat` schema (in the same `world` database):
  user_profile(user_id PK, created_at, last_seen)          -- the Google identity (verified sub)
  conversation(conversation_id PK, source/state bytes, dataset version, activity/expiry timestamps)
  user_conversation(user_id, conversation_id, created_at)  -- ownership link (PK both)
conversation_id doubles as the name of that conversation's data schema (validated `c_<32 hex>`).
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from engine import config
from engine.auth import is_api_principal
from engine.decomposition import DECOMPOSED_MODEL
from engine.analysis import (
    MAX_ANALYSIS_SNAPSHOT_BYTES,
    AnalysisConflict,
    AnalysisError,
    canonical_analysis_slug,
)
from engine.numeric import wire_value, json_dumps
from engine.pg import _pg
from engine.request_validation import stored_json

# conversation_id is also a Postgres schema name — keep it a safe, fixed-shape identifier.
_ID_RE = re.compile(r"^c_[0-9a-f]{32}$")
MAX_CONVERSATION_KEY_CHARS = 512
MAX_STATE_BYTES = 1 * 1024 * 1024
MAX_PAGE_SIZE = 100
MAX_DATASET_OPS = 200
MAX_DATASET_OP_BYTES = 64 * 1024
MAX_ANALYSES_PER_CONVERSATION = 50
MAX_ANALYSIS_REVISIONS = 100
_ANALYSIS_ID_RE = re.compile(r"^a_[0-9a-f]{32}$")
_ANALYSIS_RESPONSE_FIELDS = (
    "question", "as_of", "sql", "result", "views", "model", "meaning_join",
    "provenance", "warnings", "calculations", "computation", "currency", "analysis",
    "dataset_semantics", "reference", "present", "deterministic", "read_as", "selection", "coverage",
    "unit", "unmatched", "check",
)


class DatasetOpsLimitError(ValueError):
    """The conversation's semantic-operation audit log has reached its bounded quota."""


class NotOwned(Exception):
    """The conversation does not exist, or is not owned by this user (we do not distinguish — no enumeration)."""


class QuotaExceeded(ValueError):
    """The authenticated user has reached a bounded durable-storage quota."""


class SourceChanged(Exception):
    """A question named a source snapshot the conversation no longer holds: the client uploads its sheets
    again (``sync_conversation_source``) and asks with the hash that returns. A sync whose sheets were edited from a
    snapshot the conversation no longer holds is refused the same way (its ``base``)."""

    def __init__(self, source_hash):
        super().__init__("the conversation's sheets changed; upload them again")
        self.source_hash = source_hash


def _new_id():
    return "c_" + uuid.uuid4().hex


def _new_analysis_id():
    return "a_" + uuid.uuid4().hex


def _store_tables(sheets):
    """The uploaded CSVs (name+data) kept so a conversation re-opens with its source in a fresh
    browser session, and so a GCS-archived schema can be re-hydrated end-to-end. A sheet's own name
    (``display_name``) is kept where the record does not give it already (engine/request_validation.py
    display_names): a tab a sidebar sent is named by its import record, so the snapshot of every chat
    begun in one keeps the hash it had before names were kept, and no answer there reads as stale."""
    from engine.request_validation import display_names, validate_import_metadata, validate_source

    out, names = [], []
    for s in (sheets or []):
        if isinstance(s, dict) and (s.get("data") or "").strip():
            table = {"name": s.get("name") or "table", "data": s["data"]}
            source = s.get("source")
            if isinstance(source, dict) and isinstance(source.get("kind"), str):
                table["source"] = validate_source(source)
            imported = validate_import_metadata(s.get("import"))
            if imported is not None:
                table["import"] = imported
            out.append(table)
            names.append(s.get("display_name"))
    out = out[:8]
    for table, name, given in zip(out, names, display_names(out)):
        if name and name != given:
            table["display_name"] = name
    return out


def _encoded_size(stored_tables) -> int:
    return stored_json(stored_tables, "an uploaded sheet")[1]


def source_snapshot_hash(sheets) -> str:
    """Hash the uploaded source snapshot independently of question-local enrichments."""
    stored_tables = sorted(
        _store_tables(sheets), key=lambda table: (str(table["name"]), str(table["data"])),
    )
    encoded = json.dumps(stored_tables, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _expiry(user_id=None, now=None):
    """When a conversation lapses after its last activity: an API key's chats sooner (engine.auth.is_api_principal),
    since each is resent whole on every turn and one key serves a router's every user."""
    current = now or datetime.now(timezone.utc)
    days = config.api_conversation_retention_days() if is_api_principal(user_id) else config.conversation_retention_days()
    return current + timedelta(days=days)


def _user_metadata_bytes(cur, user_id) -> int:
    cur.execute('SELECT COALESCE(SUM(c.source_bytes + c.state_bytes), 0) '
                'FROM "chat"."conversation" c '
                'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                'WHERE uc.user_id = %s', (user_id,))
    conversation_bytes = int(cur.fetchone()[0] or 0)
    cur.execute('SELECT COALESCE(SUM(ar.response_bytes), 0) '
                'FROM "chat"."analysis_revision" ar '
                'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                'JOIN "chat"."user_conversation" uc ON uc.conversation_id = a.conversation_id '
                'WHERE uc.user_id = %s', (user_id,))
    analysis_bytes = int(cur.fetchone()[0] or 0)
    cur.execute('SELECT COALESCE(SUM(t.turn_bytes), 0) '
                'FROM "chat"."conversation_turn" t '
                'JOIN "chat"."user_conversation" uc ON uc.conversation_id = t.conversation_id '
                'WHERE uc.user_id = %s', (user_id,))
    return conversation_bytes + analysis_bytes + int(cur.fetchone()[0] or 0)


def _check_storage(cur, user_id, *, previous=0, replacement=0):
    projected = _user_metadata_bytes(cur, user_id) - int(previous) + int(replacement)
    limit = config.max_api_conversation_storage_bytes() if is_api_principal(user_id) else config.max_conversation_storage_bytes()
    if projected > limit:
        raise QuotaExceeded("conversation storage limit reached")


def _owned(user_id, conversation_id) -> bool:
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT 1 FROM "chat"."user_conversation" WHERE conversation_id = %s AND user_id = %s',
                    (conversation_id, user_id))
        found = cur.fetchone() is not None
        conn.commit()
        return found
    finally:
        conn.close()


def keyed_conversation_id(user_id, key) -> str:
    """The conversation an API key's chat is: one id per (principal, chat key), so every turn of one chat a router
    resends whole names the same conversation (orchestrator/openai_api.py conversation_key). The key holds the
    principal, so no other principal's key reaches it; ownership is still checked as for any id."""
    if not isinstance(key, str) or not 1 <= len(key) <= MAX_CONVERSATION_KEY_CHARS:
        raise ValueError("conversation key must be 1 to %d characters" % MAX_CONVERSATION_KEY_CHARS)
    return "c_" + hashlib.sha256(f"{user_id}\x00{key}".encode("utf-8")).hexdigest()[:32]


def keyed_source(user_id, key):
    """(the sheets an API key's chat stores, their hash), or ([], "") where its key names no conversation yet, or one
    that lapsed: what the rows it sends as changed are applied to (engine/changed_rows.py), and the ``base`` the result
    is stored on."""
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT c.tables, c.source_hash FROM "chat"."conversation" c '
                    'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                    'WHERE c.conversation_id = %s AND uc.user_id = %s', (keyed_conversation_id(user_id, key), user_id))
        row = cur.fetchone()
        conn.commit()
        return (row[0] or [], row[1] or "") if row else ([], "")
    finally:
        conn.close()


def resolve_conversation(user_id, conversation_id, initial_prompt, sheets, *, minted_id=None):
    """Return the conversation id to use as the working schema. Upserts the user profile.
    If `conversation_id` is given it MUST belong to `user_id` (else NotOwned). Otherwise a new
    conversation is minted, owned by `user_id`, storing the opening prompt + the uploaded tables:
    under `minted_id` when given (keyed_conversation_id), else a random id.
    `user_id` is always the server-verified token subject — never client-supplied."""
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            cur.execute('INSERT INTO "chat"."user_profile" (user_id) VALUES (%s) '
                        'ON CONFLICT (user_id) DO UPDATE SET last_seen = now()', (user_id,))
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                        (f"prereasoner-conversation-quota:{user_id}",))
            stored_tables = _store_tables(sheets)
            source_bytes = _encoded_size(stored_tables)
            source_hash = source_snapshot_hash(stored_tables)
            if conversation_id:
                if not _ID_RE.match(conversation_id):
                    raise NotOwned("bad conversation id")
                cur.execute('SELECT 1 FROM "chat"."user_conversation" '
                            'WHERE conversation_id = %s AND user_id = %s', (conversation_id, user_id))
                if not cur.fetchone():
                    raise NotOwned("conversation not found")     # not yours OR absent — same answer
                # A client uploads a sheet when it opens, before anyone asks: the first question names the chat.
                if initial_prompt:
                    cur.execute('UPDATE "chat"."conversation" SET initial_prompt = %s '
                                "WHERE conversation_id = %s AND COALESCE(initial_prompt, '') = ''",
                                (initial_prompt[:2000], conversation_id))
                # Keep the stored source tables in step with the schema this run rebuilds, so a later
                # re-open (get_conversation) — and a GCS archive — never diverges from the live data.
                if sheets:
                    cur.execute('SELECT source_bytes, source_hash FROM "chat"."conversation" '
                                'WHERE conversation_id = %s',
                                (conversation_id,))
                    previous_row = cur.fetchone()
                    previous = int(previous_row[0] or 0)
                    if previous_row[1] == source_hash:
                        # The same sheets: nothing to store again. Every question rewrote them before
                        # questions could name their source by hash (2026-10-02).
                        cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), '
                                    'expires_at = %s WHERE conversation_id = %s',
                                    (_expiry(user_id), conversation_id))
                        conn.commit()
                        return conversation_id
                    _check_storage(cur, user_id, previous=previous, replacement=source_bytes)
                    source_changed = bool(previous_row[1] and previous_row[1] != source_hash)
                    if source_changed:
                        cur.execute('UPDATE "chat"."analysis" SET stale = true, updated_at = now() '
                                    'WHERE conversation_id = %s', (conversation_id,))
                    cur.execute('UPDATE "chat"."conversation" SET tables = %s, source_hash = %s, source_bytes = %s, '
                                'dataset_version = dataset_version + %s, last_active_at = now(), expires_at = %s '
                                'WHERE conversation_id = %s',
                                (json.dumps(stored_tables), source_hash, source_bytes, int(source_changed),
                                 _expiry(user_id), conversation_id))
                else:
                    cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), expires_at = %s '
                                'WHERE conversation_id = %s', (_expiry(user_id), conversation_id))
                conn.commit()
                return conversation_id
            cur.execute('SELECT count(*) FROM "chat"."user_conversation" uc '
                        'JOIN "chat"."conversation" c ON c.conversation_id = uc.conversation_id '
                        'WHERE uc.user_id = %s AND c.expires_at > now()', (user_id,))
            if int(cur.fetchone()[0]) >= (config.max_api_conversations() if is_api_principal(user_id) else config.max_conversations_per_user()):
                raise QuotaExceeded("conversation limit reached; delete a saved chat from Chats to start another one")
            _check_storage(cur, user_id, replacement=source_bytes)
            cid = minted_id or _new_id()
            cur.execute('INSERT INTO "chat"."conversation" '
                        '(conversation_id, initial_prompt, tables, source_hash, source_bytes, expires_at) '
                        'VALUES (%s, %s, %s, %s, %s, %s)' + (' ON CONFLICT (conversation_id) DO NOTHING' if minted_id else ''),
                        (cid, (initial_prompt or "")[:2000], json.dumps(stored_tables), source_hash,
                         source_bytes, _expiry(user_id)))
            if minted_id and cur.rowcount == 0:
                # Two first turns of one keyed chat raced and the other minted it: it is this one, if ours.
                conn.rollback()
                return resolve_conversation(user_id, cid, initial_prompt, sheets)
            cur.execute('INSERT INTO "chat"."user_conversation" (user_id, conversation_id) VALUES (%s, %s)',
                        (user_id, cid))
            conn.commit()
            return cid
        except Exception:                                    # never leave a half-written / aborted transaction
            try:
                conn.rollback()
            except Exception:                                # noqa: BLE001
                pass
            raise
    finally:
        conn.close()


def sync_conversation_source(user_id, conversation_id, sheets, initial_prompt="", *, key=None, base=None):
    """Store the sheets a conversation's questions run on, without running a question: the one upload.

    Every client uploads here when its sheets change, then asks by ``conversation_id`` and the returned
    ``source_hash``, so a question carries no rows (2026-10-02). With no ``conversation_id`` the upload
    starts a conversation. A changed source marks analyses stale and advances the dataset version; the
    existing answer remains renderable until the user explicitly recalculates it. The same sheets store
    nothing again (``changed`` false). ``stale``: whether the answer the conversation shows read older sheets than
    these (_answer_stale), so a client learns it from the sync itself.

    ``key`` names the conversation by an API key's chat instead (keyed_conversation_id): the first upload of the
    chat starts it under that id, every later one is that conversation's. A chat syncs with every question, so the
    tables it already holds are not written again.

    ``base`` names the stored snapshot the client's sheets were edited from (the web page's copy:
    web/public/lib/workbook-conversations.js syncSheets). When the conversation stores another snapshot by then,
    neither ``base`` nor these sheets, the sync stores nothing and raises SourceChanged with the stored hash: another
    tab, device or the sidebar synced since, and these sheets, sent whole, would put back the cells that sync changed
    without a word to either (the lost update the e97ce2b5 gate found, 2026-12-18). The page merges its edit into the
    stored sheets and sends again on their hash, and so does the server with the rows an API key's chat sends as changed
    (engine/server.py _post_conv_sync). A client whose sheets are the source itself (the Sheets sidebar, the Excel pane,
    an API key's chat that sends its tables whole) names no base. No upload may hold no sheet; changed rows may leave
    an API key's chat none, once they have removed its last row.
    """
    stored_tables = _store_tables(sheets)
    if not stored_tables and (key is None or base is None):
        raise ValueError("at least one source table is required")
    if key is not None:
        if conversation_id:
            raise ValueError("name a conversation by its id or by its key, not both")
        keyed = keyed_conversation_id(user_id, key)
        if not _owned(user_id, keyed):
            created = resolve_conversation(user_id, None, initial_prompt, sheets, minted_id=keyed)
            return {"conversation_id": created, "changed": True,
                    "source_hash": source_snapshot_hash(stored_tables), "dataset_version": 1, "stale": False}
        conversation_id = keyed
    if not conversation_id:
        created = resolve_conversation(user_id, None, initial_prompt, sheets)
        return {"conversation_id": created, "changed": True,
                "source_hash": source_snapshot_hash(stored_tables), "dataset_version": 1, "stale": False}
    if not _ID_RE.match(conversation_id):
        raise NotOwned("bad conversation id")
    source_bytes = _encoded_size(stored_tables)
    source_hash = source_snapshot_hash(stored_tables)
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                        (f"prereasoner-conversation-quota:{user_id}",))
            cur.execute('SELECT c.source_bytes, c.source_hash, c.dataset_version '
                        'FROM "chat"."conversation" c '
                        'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                        'WHERE c.conversation_id = %s AND uc.user_id = %s FOR UPDATE',
                        (conversation_id, user_id))
            row = cur.fetchone()
            if not row:
                raise NotOwned("conversation not found")
            if base is not None and row[1] and row[1] not in (base, source_hash):
                raise SourceChanged(row[1])
            changed = bool(row[1] and row[1] != source_hash)
            if key is not None and row[1] == source_hash:
                cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), expires_at = %s '
                            'WHERE conversation_id = %s', (_expiry(user_id), conversation_id))
            else:
                _check_storage(cur, user_id, previous=int(row[0] or 0), replacement=source_bytes)
                if changed:
                    cur.execute('UPDATE "chat"."analysis" SET stale = true, updated_at = now() '
                                'WHERE conversation_id = %s', (conversation_id,))
                cur.execute('UPDATE "chat"."conversation" SET tables = %s, source_hash = %s, source_bytes = %s, '
                            'dataset_version = dataset_version + %s, last_active_at = now(), expires_at = %s '
                            'WHERE conversation_id = %s',
                            (json.dumps(stored_tables), source_hash, source_bytes, int(changed),
                             _expiry(user_id), conversation_id))
            version = int(row[2] or 0) + int(changed)
            stale = _answer_stale(cur, conversation_id, version)     # the page learns it from the sync, not a reload
            conn.commit()
            return {"conversation_id": conversation_id, "changed": changed,
                    "source_hash": source_hash, "dataset_version": version, "stale": stale}
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            raise
    finally:
        conn.close()


def load_dataset_ops(conversation_id):
    """The conversation's append-only dataset-semantics op log (engine/dataset_semantics.py).

    Called AFTER resolve_conversation authorized the id, so ownership is already settled. A
    pre-migration database (no dataset_ops column) reads as an empty log rather than an error —
    the feature simply stays inert until chat migration v4 runs."""
    conn = _pg()
    try:
        cur = conn.cursor()
        try:
            cur.execute('SELECT dataset_ops FROM "chat"."conversation" WHERE conversation_id = %s',
                        (conversation_id,))
        except Exception:                                    # noqa: BLE001 — column absent pre-migration
            conn.rollback()
            return []
        row = cur.fetchone()
        ops = row[0] if row else None
        return ops if isinstance(ops, list) else []
    finally:
        conn.close()


def append_dataset_ops(conversation_id, new_ops):
    """Append validated ops to the conversation's log and return the FULL updated log.

    Append-only by construction: the log is the audit history (a later `set` supersedes an earlier
    one at REPLAY time, in dataset_semantics.effective — never by rewriting the stored list)."""
    if not new_ops:
        return load_dataset_ops(conversation_id)
    conn = _pg()
    try:
        cur = conn.cursor()
        # Lock and bound the complete log before writing. Per-request limits are not enough:
        # repeated turns must not grow one JSONB value without bound or bypass the conversation quota.
        cur.execute('SELECT dataset_ops FROM "chat"."conversation" '
                    'WHERE conversation_id = %s FOR UPDATE', (conversation_id,))
        row = cur.fetchone()
        if row is None:
            conn.rollback()
            return []
        existing = row[0] if isinstance(row[0], list) else []
        combined = existing + list(new_ops)
        # ASCII escaping keeps lone surrogate/control input from making the DB write fail with a
        # UnicodeEncodeError; the JSON value decodes back to the original text on reads.
        encoded = json.dumps(combined, ensure_ascii=True, separators=(",", ":"))
        if len(combined) > MAX_DATASET_OPS or len(encoded.encode("utf-8")) > MAX_DATASET_OP_BYTES:
            raise DatasetOpsLimitError(
                f"this conversation has reached its dataset-semantics limit ({MAX_DATASET_OPS} operations)"
            )
        cur.execute('UPDATE "chat"."analysis" SET stale = true, updated_at = now() '
                    'WHERE conversation_id = %s', (conversation_id,))
        cur.execute(
            'UPDATE "chat"."conversation" SET dataset_ops = %s::jsonb, '
            'dataset_version = dataset_version + 1 '
            'WHERE conversation_id = %s RETURNING dataset_ops',
            (encoded, conversation_id))
        row = cur.fetchone()
        conn.commit()
        return row[0] if row and isinstance(row[0], list) else list(new_ops)
    except Exception:
        try:
            conn.rollback()
        except Exception:                                    # noqa: BLE001
            pass
        raise
    finally:
        conn.close()


def _owned_analysis(cur, user_id, conversation_id, analysis_id, *, lock=False):
    if not _ID_RE.fullmatch(conversation_id or "") or not _ANALYSIS_ID_RE.fullmatch(analysis_id or ""):
        raise NotOwned("analysis not found")
    cur.execute(
        'SELECT a.slug, a.latest_question, a.latest_revision, a.stale '
        'FROM "chat"."analysis" a '
        'JOIN "chat"."user_conversation" uc ON uc.conversation_id = a.conversation_id '
        'WHERE a.analysis_id = %s AND a.conversation_id = %s AND uc.user_id = %s'
        + (' FOR UPDATE' if lock else ''),
        (analysis_id, conversation_id, user_id),
    )
    row = cur.fetchone()
    if row is None:
        raise NotOwned("analysis not found")
    return row


def _renamed_analysis(cur, conversation_id, analysis_id, stored, requested):
    """Rename an analysis in place to a name made of its stored name's words, without some of them.

    A follow-up drops the filter words its question no longer asks about: "orders in paris" headed a
    Lyon answer (Chrome gate, 2026-10-02; orchestrator._without_dropped_filters). The analysis id, its
    links and its revision history stay; the next revision's sheets carry the new name. Any other name
    is not this analysis's, and a name another analysis of the conversation holds stays that one's.
    """
    words = stored.split("_")
    kept = iter(words)
    if not all(word in kept for word in requested.split("_")) or len(requested) >= len(stored):
        raise AnalysisError("analysis slug does not match analysis_id")
    cur.execute('SELECT 1 FROM "chat"."analysis" WHERE conversation_id = %s AND slug = %s '
                'AND analysis_id <> %s', (conversation_id, requested, analysis_id))
    if cur.fetchone() is not None:
        return stored
    cur.execute('UPDATE "chat"."analysis" SET slug = %s WHERE analysis_id = %s', (requested, analysis_id))
    return requested


def _retired_analysis(cur, conversation_id) -> bool:
    """Delete the analysis asked longest ago of an API key's chat that holds the most it may, and say whether one went:
    not one still being answered. The chat is one session for as long as its caller keeps it (a form's, everyone's who
    asks of it) and it cannot be begun again (2026-12-26). A page of it (engine/page_token.py) opens the analyses it
    holds, and shows an earlier answer without steps to open (_without_retired)."""
    cur.execute('DELETE FROM "chat"."analysis" WHERE analysis_id = ('
                'SELECT ar.analysis_id FROM "chat"."analysis_revision" ar '
                'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id WHERE a.conversation_id = %s '
                'GROUP BY ar.analysis_id HAVING MAX(CASE WHEN ar.status = %s '
                'AND ar.created_at > now() - interval \'1 hour\' THEN 1 ELSE 0 END) = 0 '
                'ORDER BY MAX(ar.created_at), ar.analysis_id LIMIT 1)', (conversation_id, "pending"))
    return cur.rowcount == 1


def _retired_revision(cur, analysis_id) -> bool:
    """Delete the oldest revision of an API key's analysis that holds the most it may, and say whether one went: not the
    answer it stands on, nor one still being answered."""
    cur.execute('DELETE FROM "chat"."analysis_revision" WHERE analysis_id = %s AND revision = ('
                'SELECT MIN(ar.revision) FROM "chat"."analysis_revision" ar '
                'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                'WHERE ar.analysis_id = %s AND ar.status <> %s AND ar.revision <> a.latest_revision)',
                (analysis_id, analysis_id, "pending"))
    return cur.rowcount == 1


def begin_analysis(user_id, conversation_id, spec, question, *, request_input_hash,
                   request_source_hash):
    """Reserve one create/modify revision and return its server-owned descriptor, with ``decomposed``: whether the
    answered revision a modify revises was built by a decomposition (engine/decomposition.py DECOMPOSED_MODEL). The
    server takes ``decomposed`` off before the descriptor reaches the client (engine/server.py)."""
    action = spec["action"]
    if action not in {"create", "modify"}:
        raise AnalysisError("only create or modify starts an analysis revision")
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                    (f"prereasoner-conversation:{conversation_id}",))
        cur.execute('SELECT c.source_hash, c.dataset_version FROM "chat"."conversation" c '
                    'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                    'WHERE c.conversation_id = %s AND uc.user_id = %s', (conversation_id, user_id))
        conversation_row = cur.fetchone()
        if conversation_row is None:
            raise NotOwned("conversation not found")
        if not re.fullmatch(r"[0-9a-f]{64}", str(request_source_hash)):
            raise AnalysisError("analysis source hash is invalid")
        if conversation_row[0] != request_source_hash:
            raise AnalysisConflict("source tables changed while the analysis was starting; retry")
        dataset_version = int(conversation_row[1] or 1)
        cur.execute(
            'DELETE FROM "chat"."analysis" a WHERE a.conversation_id = %s '
            'AND a.latest_revision = 0 AND a.created_at < now() - interval \'1 hour\' '
            'AND NOT EXISTS (SELECT 1 FROM "chat"."analysis_revision" ar '
            'WHERE ar.analysis_id = a.analysis_id AND ar.status = \'complete\')',
            (conversation_id,),
        )
        input_hash = request_input_hash
        if not re.fullmatch(r"[0-9a-f]{64}", str(input_hash)):
            raise AnalysisError("analysis input hash is invalid")
        if action == "create":
            cur.execute('SELECT COUNT(*) FROM "chat"."analysis" WHERE conversation_id = %s',
                        (conversation_id,))
            if int(cur.fetchone()[0] or 0) >= MAX_ANALYSES_PER_CONVERSATION and not (
                    is_api_principal(user_id) and _retired_analysis(cur, conversation_id)):
                raise QuotaExceeded("conversation has too many analyses")
            requested = canonical_analysis_slug(spec["slug"])
            cur.execute('SELECT slug FROM "chat"."analysis" WHERE conversation_id = %s',
                        (conversation_id,))
            used = {str(row[0]) for row in cur.fetchall()}
            slug = requested
            suffix = 2
            while slug in used:
                tail = f"_{suffix}"
                slug = requested[:40 - len(tail)].rstrip("_") + tail
                suffix += 1
            analysis_id = _new_analysis_id()
            cur.execute(
                'INSERT INTO "chat"."analysis" '
                '(analysis_id, conversation_id, slug) VALUES (%s, %s, %s)',
                (analysis_id, conversation_id, slug),
            )
            revision = 1
            decomposed = False
        else:
            analysis_id = spec.get("analysis_id")
            row = _owned_analysis(cur, user_id, conversation_id, analysis_id, lock=True)
            # Whether a decomposition built the answered revision this one revises: a long question revising it is
            # decomposed again (engine/decomposition.py revises_decomposition).
            cur.execute('SELECT response->>%s FROM "chat"."analysis_revision" '
                        'WHERE analysis_id = %s AND revision = %s AND status = %s',
                        ("model", analysis_id, int(row[2] or 0), "complete"))
            answered = cur.fetchone()
            decomposed = answered is not None and answered[0] == DECOMPOSED_MODEL
            slug = str(row[0])
            requested = canonical_analysis_slug(spec["slug"])
            if requested != slug:
                slug = _renamed_analysis(cur, conversation_id, analysis_id, slug, requested)
            cur.execute('UPDATE "chat"."analysis_revision" SET status = %s, completed_at = now() '
                        'WHERE analysis_id = %s AND status = %s '
                        'AND created_at < now() - interval \'1 hour\'',
                        ("failed", analysis_id, "pending"))
            cur.execute('SELECT COUNT(*), COALESCE(MAX(revision), 0) '
                        'FROM "chat"."analysis_revision" WHERE analysis_id = %s', (analysis_id,))
            revision_count, max_revision = cur.fetchone()
            if int(revision_count or 0) >= MAX_ANALYSIS_REVISIONS and not (
                    is_api_principal(user_id) and _retired_revision(cur, analysis_id)):
                raise QuotaExceeded("analysis has too many revisions")
            revision = int(max_revision or 0) + 1
        cur.execute(
            'INSERT INTO "chat"."analysis_revision" '
            '(analysis_id, revision, action, question, status, input_hash, dataset_version) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s)',
            (analysis_id, revision, action, question, "pending", input_hash, dataset_version),
        )
        conn.commit()
        return {"analysis_id": analysis_id, "slug": slug, "revision": revision,
                "dataset_version": dataset_version, "action": action, "stale": False, "decomposed": decomposed}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _snapshot_value(value):
    if isinstance(value, Decimal):
        return wire_value(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def complete_analysis(user_id, conversation_id, descriptor, question, response):
    """Commit the exact answered response for one reserved analysis revision."""
    analysis_id = descriptor["analysis_id"]
    revision = int(descriptor["revision"])
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                    (f"prereasoner-conversation-quota:{user_id}",))
        cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                    (f"prereasoner-conversation:{conversation_id}",))
        _owned_analysis(cur, user_id, conversation_id, analysis_id, lock=True)
        cur.execute('SELECT ar.status, ar.dataset_version, c.dataset_version '
                    'FROM "chat"."analysis_revision" ar '
                    'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                    'JOIN "chat"."conversation" c ON c.conversation_id = a.conversation_id '
                    'WHERE ar.analysis_id = %s AND ar.revision = %s FOR UPDATE',
                    (analysis_id, revision))
        row = cur.fetchone()
        if row is None or row[0] != "pending":
            raise AnalysisConflict("analysis revision is no longer pending")
        stale = row[1] != row[2]
        snapshot = {key: response[key] for key in _ANALYSIS_RESPONSE_FIELDS if key in response}
        snapshot_analysis = dict(snapshot.get("analysis") or descriptor)
        snapshot_analysis["stale"] = stale
        snapshot["analysis"] = snapshot_analysis
        encoded = json_dumps(
            snapshot, default=_snapshot_value, ensure_ascii=False, separators=(",", ":"),
        )
        response_bytes = len(encoded.encode("utf-8"))
        if response_bytes > MAX_ANALYSIS_SNAPSHOT_BYTES:
            raise QuotaExceeded("analysis workbook is too large")
        _check_storage(cur, user_id, replacement=response_bytes)
        cur.execute(
            'UPDATE "chat"."analysis_revision" SET status = %s, response = %s::jsonb, '
            'response_bytes = %s, completed_at = now() '
            'WHERE analysis_id = %s AND revision = %s',
            ("complete", encoded, response_bytes, analysis_id, revision),
        )
        cur.execute(
            'UPDATE "chat"."analysis" SET latest_question = %s, latest_revision = %s, '
            'stale = %s, updated_at = now() WHERE analysis_id = %s AND latest_revision < %s',
            (question, revision, stale, analysis_id, revision),
        )
        conn.commit()
        return snapshot
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fail_analysis(user_id, conversation_id, descriptor):
    """Tombstone a failed revision without disturbing the last completed workbook."""
    conn = _pg()
    try:
        cur = conn.cursor()
        analysis_id = descriptor["analysis_id"]
        cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                    (f"prereasoner-conversation:{conversation_id}",))
        _owned_analysis(cur, user_id, conversation_id, analysis_id, lock=True)
        cur.execute('UPDATE "chat"."analysis_revision" SET status = %s, completed_at = now() '
                    'WHERE analysis_id = %s AND revision = %s AND status = %s',
                    ("failed", analysis_id, descriptor["revision"], "pending"))
        cur.execute('SELECT latest_revision FROM "chat"."analysis" WHERE analysis_id = %s',
                    (analysis_id,))
        row = cur.fetchone()
        if descriptor.get("action") == "create" and row and int(row[0] or 0) == 0:
            cur.execute('DELETE FROM "chat"."analysis" WHERE analysis_id = %s', (analysis_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def cancel_analysis(user_id, conversation_id, descriptor):
    """Remove an unanswered reservation used only to request decomposition.

    This is not a failed execution: no executable plan existed yet. Deleting the
    empty pending row lets the one bounded retry retain the next visible revision
    number instead of creating a misleading failed-revision gap.
    """
    conn = _pg()
    try:
        cur = conn.cursor()
        analysis_id = descriptor["analysis_id"]
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (f"prereasoner-conversation:{conversation_id}",),
        )
        _owned_analysis(cur, user_id, conversation_id, analysis_id, lock=True)
        cur.execute(
            'DELETE FROM "chat"."analysis_revision" '
            'WHERE analysis_id = %s AND revision = %s AND status = %s',
            (analysis_id, descriptor["revision"], "pending"),
        )
        cur.execute(
            'SELECT latest_revision FROM "chat"."analysis" WHERE analysis_id = %s',
            (analysis_id,),
        )
        row = cur.fetchone()
        if descriptor.get("action") == "create" and row and int(row[0] or 0) == 0:
            cur.execute('DELETE FROM "chat"."analysis" WHERE analysis_id = %s', (analysis_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_analyses(user_id, conversation_id):
    """Return the compact, authoritative catalog supplied to the orchestrator. The analysis the conversation's last
    answer showed is ``latest`` (_shown_analysis, from the turns kept): the catalog's order cannot say it, a sync of
    changed sheets setting every analysis's updated_at at once, so they tie and fall to their ids; the chat names it
    to the model, which a follow-up that changes only a filter modifies (customer-orders' "how about Belgium?" revised
    the count where the total was shown: 2 of 5 Chrome runs and 1 in 40 sends, 2026-12-18)."""
    if not _ID_RE.fullmatch(conversation_id or ""):
        raise NotOwned("conversation not found")
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            'SELECT a.analysis_id, a.slug, a.latest_question, a.latest_revision, a.stale '
            'FROM "chat"."analysis" a '
            'JOIN "chat"."user_conversation" uc ON uc.conversation_id = a.conversation_id '
            'WHERE a.conversation_id = %s AND uc.user_id = %s AND a.latest_revision > 0 '
            'ORDER BY a.updated_at, a.analysis_id',
            (conversation_id, user_id),
        )
        rows = cur.fetchall()
        if not rows:
            cur.execute('SELECT 1 FROM "chat"."user_conversation" '
                        'WHERE conversation_id = %s AND user_id = %s', (conversation_id, user_id))
            if cur.fetchone() is None:
                raise NotOwned("conversation not found")
            return []
        shown = _shown_analysis(cur, conversation_id)
        return [{"analysis_id": row[0], "slug": row[1], "latest_question": str(row[2])[:240],
                 "revision": int(row[3]), "stale": bool(row[4]), "latest": row[0] == shown} for row in rows]
    finally:
        conn.close()


def get_analysis_revision(user_id, conversation_id, analysis_id, revision=None):
    """Load one exact completed workbook revision for a rail hyperlink."""
    if revision is not None and (
        not isinstance(revision, int) or isinstance(revision, bool)
        or revision < 1 or revision > 1_000_000
    ):
        raise AnalysisError("analysis revision is invalid")
    conn = _pg()
    try:
        cur = conn.cursor()
        row = _owned_analysis(cur, user_id, conversation_id, analysis_id)
        slug, latest_question, latest_revision, _latest_stale = row
        selected = int(revision if revision is not None else (latest_revision or 0))
        if selected < 1:
            raise AnalysisError("analysis has no completed revision")
        cur.execute('SELECT ar.question, ar.action, ar.response, ar.input_hash, '
                    'ar.dataset_version, c.dataset_version '
                    'FROM "chat"."analysis_revision" ar '
                    'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                    'JOIN "chat"."conversation" c ON c.conversation_id = a.conversation_id '
                    'WHERE ar.analysis_id = %s AND ar.revision = %s AND ar.status = %s',
                    (analysis_id, selected, "complete"))
        revision_row = cur.fetchone()
        if revision_row is None or not isinstance(revision_row[2], dict):
            raise AnalysisError("analysis revision not found")
        descriptor = {"analysis_id": analysis_id, "slug": slug, "revision": selected,
                      "action": revision_row[1],
                      "stale": bool(_latest_stale or revision_row[4] != revision_row[5])}
        response = dict(revision_row[2])
        response["analysis"] = descriptor
        return {"analysis": descriptor, "question": revision_row[0] or latest_question,
                "response": response}
    finally:
        conn.close()


def _analysis_turn_from_state(state, analysis_id, revision):
    """Return the display turn for one immutable analysis revision, if this snapshot contains it.

    Web conversations store ``q`` while the Sheets sidebar stores ``question``. Both retain the
    same analysis descriptor, so the immutable id + revision is the only safe association. Never
    fall back to question text because separate revisions may reuse the same canonical question.
    """
    if isinstance(state, str):
        try:
            state = json.loads(state)
        except (TypeError, ValueError):
            return None
    if not isinstance(state, dict) or not isinstance(state.get("turns"), list):
        return None
    for turn in reversed(state["turns"]):
        if not isinstance(turn, dict):
            continue
        descriptor = turn.get("analysis")
        if not isinstance(descriptor, dict):
            continue
        try:
            exact_revision = int(descriptor.get("revision")) == int(revision)
        except (TypeError, ValueError):
            exact_revision = False
        if descriptor.get("analysis_id") != analysis_id or not exact_revision:
            continue
        question = turn.get("question") if "question" in turn else turn.get("q")
        return {
            "question": str(question or "")[:10_000],
            "reply": str(turn.get("reply") or "")[:100_000],
        }
    return None


def get_analysis_turn(user_id, conversation_id, analysis_id, revision):
    """Load the prose turn associated with an owned analysis revision.

    The turns the server kept (TurnStore) name it first: the turn whose answer, or whose retry's answer, is that
    revision. A chat from before turns were kept is read from its clients' snapshots: Sheets keeps its iframe
    transcript in ``sheet_session`` while the web host keeps its transcript in ``conversation.state``. Inspecting
    both prevents an old web session from showing the right workbook beside an unrelated chat answer.
    """
    if (not _ID_RE.fullmatch(conversation_id or "")
            or not _ANALYSIS_ID_RE.fullmatch(analysis_id or "")):
        raise NotOwned("analysis not found")
    if (not isinstance(revision, int) or isinstance(revision, bool)
            or revision < 1 or revision > 1_000_000):
        raise AnalysisError("analysis revision is invalid")
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(
            'SELECT 1 FROM "chat"."analysis" a '
            'JOIN "chat"."user_conversation" uc ON uc.conversation_id = a.conversation_id '
            'WHERE uc.user_id = %s AND a.conversation_id = %s AND a.analysis_id = %s',
            (user_id, conversation_id, analysis_id),
        )
        if cur.fetchone() is None:
            raise NotOwned("analysis not found")
        # The turns the server kept name the turn that answered with this revision, or the retry that did.
        for kept in reversed(_turn_rows(cur, conversation_id)):
            for answer, reply in ((kept["retry"] or {}).get("analysis"), (kept["retry"] or {}).get("reply")), \
                    (kept["analysis"], kept["reply"]):
                if (isinstance(answer, dict) and answer.get("analysis_id") == analysis_id
                        and answer.get("revision") == revision):
                    return {"question": kept["question"][:10_000], "reply": str(reply or "")[:100_000]}
        cur.execute(
            'SELECT ss.sidebar_state FROM "chat"."sheet_session" ss '
            'WHERE ss.user_id = %s AND ss.conversation_id = %s '
            'ORDER BY ss.updated_at DESC LIMIT 100',
            (user_id, conversation_id),
        )
        for row in cur.fetchall():
            turn = _analysis_turn_from_state(row[0] if row else None, analysis_id, revision)
            if turn:
                return turn
        cur.execute(
            'SELECT c.state FROM "chat"."conversation" c '
            'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
            'WHERE uc.user_id = %s AND c.conversation_id = %s',
            (user_id, conversation_id),
        )
        row = cur.fetchone()
        return _analysis_turn_from_state(row[0] if row else None, analysis_id, revision)
    finally:
        conn.close()


def conversation_page(user_id, limit=50, before=None):
    """One cursor page of the user's conversations, newest first."""
    limit = max(1, min(int(limit), MAX_PAGE_SIZE))
    if before:
        try:
            before_time, before_id = str(before).rsplit("|", 1)
            before = datetime.fromisoformat(before_time.replace("Z", "+00:00"))
            if not _ID_RE.fullmatch(before_id):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError("before cursor is invalid") from exc
    conn = _pg()
    try:
        cur = conn.cursor()
        # A sheet uploaded when a client opened, with no question yet, is no chat to go back to.
        where = "WHERE uc.user_id = %s AND COALESCE(c.initial_prompt, '') <> '' "
        params = [user_id]
        if before:
            where += 'AND (c.created_at, c.conversation_id) < (%s, %s) '
            params.extend((before, before_id))
        params.append(limit + 1)
        cur.execute('SELECT c.conversation_id, c.initial_prompt, c.created_at '
                    'FROM "chat"."conversation" c '
                    'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                    f'{where}ORDER BY c.created_at DESC, c.conversation_id DESC LIMIT %s', params)
        rows = cur.fetchall()
        conn.commit()
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [{"id": r[0], "question": r[1] or "", "ts": r[2].isoformat() if r[2] else ""}
                 for r in rows]
        cursor = (f'{items[-1]["ts"]}|{items[-1]["id"]}' if has_more and items else None)
        return {"conversations": items, "next_cursor": cursor}
    finally:
        conn.close()


def list_conversations(user_id, limit=50):
    return conversation_page(user_id, limit)["conversations"]


def conversation_quota(user_id):
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT count(*) FROM chat.user_conversation WHERE user_id=%s', (user_id,))
        used = int(cur.fetchone()[0])
        size = _user_metadata_bytes(cur, user_id)
        conn.commit()
        return {'used': used, 'limit': config.max_conversations_per_user(),
                'storage_bytes': size, 'storage_limit_bytes': config.max_conversation_storage_bytes()}
    finally:
        conn.close()


def delete_conversation(user_id, conversation_id, *, rtdb_uid=None):
    """Delete a conversation the user OWNS: its metadata + its data schema. Ownership-checked (no IDOR);
    conversation_id is validated to the strict c_<32 hex> shape before it reaches SQL/DROP SCHEMA."""
    if not _ID_RE.match(conversation_id or ""):
        raise NotOwned("bad conversation id")
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            cur.execute('SELECT c.source_bytes, c.state_bytes FROM "chat"."conversation" c '
                        'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                        'WHERE c.conversation_id = %s AND uc.user_id = %s',
                        (conversation_id, user_id))
            owned = cur.fetchone()
            if not owned:
                raise NotOwned("conversation not found")       # not yours OR absent — same answer
            from engine.trace import delete_traces
            trace_count = delete_traces(rtdb_uid, conversation_id)
            cur.execute(
                'UPDATE "chat"."sheet_session" SET conversation_id = NULL, sidebar_state = NULL, '
                'state_bytes = 0, updated_at = now() '
                'WHERE user_id = %s AND conversation_id = %s',
                (user_id, conversation_id),
            )
            cur.execute('DELETE FROM "chat"."user_conversation" WHERE conversation_id = %s AND user_id = %s',
                        (conversation_id, user_id))
            cur.execute('DELETE FROM "chat"."conversation" WHERE conversation_id = %s', (conversation_id,))
            cur.execute('DROP SCHEMA IF EXISTS "%s" CASCADE' % conversation_id)   # validated c_<32hex> above
            # Retry records hold answers' rows and are not keyed by conversation: all of the user's go.
            from engine.request_replay import delete_subject_jobs
            delete_subject_jobs(cur, user_id)
            conn.commit()
            return {"deleted": conversation_id, "deleted_traces": trace_count}
        except Exception:
            try:
                conn.rollback()
            except Exception:                                  # noqa: BLE001
                pass
            raise
    finally:
        conn.close()


def stored_source(user_id, conversation_id, source_hash, *, tables=True):
    """The sheets an owned conversation stores, when they are still the snapshot ``source_hash`` names.

    A question asks by hash instead of carrying its rows. NotOwned when the conversation is absent or
    another user's; SourceChanged, with the stored hash, when the sheets were replaced since. With
    ``tables=False`` (the caller holds that snapshot parsed already) it checks both and returns None."""
    if not _ID_RE.match(conversation_id or ""):
        raise NotOwned("bad conversation id")
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute(f'SELECT {"c.tables" if tables else "NULL"}, c.source_hash FROM "chat"."conversation" c '
                    'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                    'WHERE uc.user_id = %s AND c.conversation_id = %s', (user_id, conversation_id))
        row = cur.fetchone()
        if not row:
            raise NotOwned("conversation not found")
        if (row[1] or "") != source_hash:
            raise SourceChanged(row[1] or "")
        cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), expires_at = %s '
                    'WHERE conversation_id = %s', (_expiry(user_id), conversation_id))
        conn.commit()
        return (row[0] or []) if tables else None
    finally:
        conn.close()


def get_conversation(user_id, conversation_id):
    """One conversation's opening prompt + stored tables (each with the name its person gave it,
    engine/request_validation.py display_names) + the last renderable snapshot (state), for
    re-opening it — after the same ownership check. Raises NotOwned if it isn't this user's conversation.
    `state` lets the client RESTORE what the user saw (turns, derived sheets, result) instead of re-running;
    `turns` are the turns the server kept (TurnStore), which say which turns the chat holds; `stale` whether its
    latest answer read older sheets than the ones it stores (_answer_stale)."""
    from engine.request_validation import display_names

    if not _ID_RE.match(conversation_id or ""):
        raise NotOwned("bad conversation id")
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT c.initial_prompt, c.tables, c.state, c.source_hash, c.dataset_version FROM "chat"."conversation" c '
                    'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                    'WHERE uc.user_id = %s AND c.conversation_id = %s', (user_id, conversation_id))
        row = cur.fetchone()
        turns, stale = [], False
        if row:
            cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), expires_at = %s '
                        'WHERE conversation_id = %s', (_expiry(user_id), conversation_id))
            turns = _turn_rows(cur, conversation_id)
            stale = _answer_stale(cur, conversation_id, row[4])
        conn.commit()
        if not row:
            raise NotOwned("conversation not found")
        stored = row[1] or []
        tables = [{**table, "display_name": name} for table, name in zip(stored, display_names(stored))]
        return {"conversation_id": conversation_id, "question": row[0] or "", "tables": tables,
                "state": row[2] or None, "source_hash": row[3] or "", "dataset_version": int(row[4] or 0),
                "turns": turns, "stale": stale}
    finally:
        conn.close()


def save_state(user_id, conversation_id, state):
    """Persist a RENDERABLE snapshot of the conversation (the client's own turns + derived sheets + result +
    history) so a reload restores what the user saw instead of re-running the model. Ownership-checked; the
    snapshot is opaque display JSON — it is NEVER used as SQL, an identifier, or a schema name."""
    if not _ID_RE.match(conversation_id or ""):
        raise NotOwned("bad conversation id")
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',
                        (f"prereasoner-conversation-quota:{user_id}",))
            cur.execute('SELECT c.source_bytes, c.state_bytes, c.dataset_version, c.state->\'saveOrder\' FROM "chat"."conversation" c '
                        'JOIN "chat"."user_conversation" uc ON uc.conversation_id = c.conversation_id '
                        'WHERE c.conversation_id = %s AND uc.user_id = %s',
                        (conversation_id, user_id))
            owned = cur.fetchone()
            if not owned:
                raise NotOwned("conversation not found")       # not yours OR absent
            # Page-hide can send a newer snapshot before the earlier normal request commits.
            # Compare only within one page's writer and under the existing quota lock.
            previous = owned[3] if len(owned) > 3 else None
            incoming = state.get("saveOrder") if isinstance(state, dict) else None
            if (isinstance(previous, dict) and isinstance(incoming, dict)
                    and isinstance(incoming.get("writer"), str) and incoming["writer"]
                    and previous.get("writer") == incoming["writer"]
                    and type(incoming.get("sequence")) is int and type(previous.get("sequence")) is int
                    and previous["sequence"] > incoming["sequence"] > 0):
                conn.commit()
                return {"saved": conversation_id}  # a later snapshot from this page already persisted
            stored_state = dict(state) if isinstance(state, dict) else state
            # Whether the answer is stale is the store's own fact (_answer_stale), never a hash the snapshot
            # carries: a page still sending one keeps it out of the store.
            if isinstance(stored_state, dict):
                stored_state.pop("sourceHash", None)
            # Match the browser's TextEncoder(JSON.stringify(...)) quota calculation:
            # compact UTF-8 JSON, without Python's default ASCII expansion or spaces.
            encoded, state_bytes = stored_json(stored_state, "the chat")
            if state_bytes > MAX_STATE_BYTES:
                raise QuotaExceeded("conversation state is too large")
            _check_storage(cur, user_id, previous=int(owned[1] or 0), replacement=state_bytes)
            cur.execute('UPDATE "chat"."conversation" SET state = %s, state_bytes = %s, '
                        'last_active_at = now(), expires_at = %s WHERE conversation_id = %s',
                        (encoded, state_bytes, _expiry(user_id), conversation_id))
            stale = _answer_stale(cur, conversation_id, owned[2])
            conn.commit()
            return {"saved": conversation_id, "stale": stale}
        except Exception:
            try:
                conn.rollback()
            except Exception:                                  # noqa: BLE001
                pass
            raise
    finally:
        conn.close()


MAX_TURNS_PER_CONVERSATION = 2000
MAX_TURNS_READ = 500        # the latest turns a chat opens with; an older turn stays as its client's snapshot saved it


def _encoded_turn(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _turn_bytes(question, reply, *objects) -> int:
    return (len(question.encode("utf-8")) + len(reply.encode("utf-8"))
            + sum(len(encoded.encode("utf-8")) for encoded in objects if encoded is not None))


def _turn_rows(cur, conversation_id) -> list[dict]:
    """The chat's latest MAX_TURNS_READ kept turns, in the order they settled."""
    cur.execute('SELECT turn_key, seq, question, status, reply, analysis, mark, retry, calls '
                'FROM "chat"."conversation_turn" WHERE conversation_id = %s ORDER BY seq DESC LIMIT %s',
                (conversation_id, MAX_TURNS_READ))
    return [{"key": row[0], "seq": int(row[1]), "question": row[2] or "", "status": row[3], "reply": row[4] or "",
             "analysis": row[5] or None, "check": row[6] or None, "retry": row[7] or None, "calls": row[8] or None}
            for row in reversed(cur.fetchall())]


def _without_retired(cur, conversation_id, turns) -> None:
    """Take the analyses an API key's chat no longer holds (_retired_analysis) from its kept ``turns``: the answer stands,
    and named steps that would not open."""
    cur.execute('SELECT analysis_id FROM "chat"."analysis" WHERE conversation_id = %s', (conversation_id,))
    held = {row[0] for row in cur.fetchall()}
    for part in (part for turn in turns for part in (turn, turn["retry"]) if part and part.get("analysis")):
        if part["analysis"].get("analysis_id") not in held:
            part["analysis"] = None


_RETRIED = "retried"     # a kept retry's check state when it answered (engine/tables.py retried_check)


def _retry_answered(retry) -> bool:
    """Whether a kept retry answered (its check says retried, engine/tables.py retried_check): its answer then takes
    its turn's place in view, on every client and every reload (web/public/lib/turn-renderer.js revisedTurn)."""
    return isinstance(retry, dict) and (retry.get("check") or {}).get("state") == _RETRIED


def _last_answered_turn(cur, conversation_id):
    """The conversation's last kept turn that answered (TurnStore, the highest seq with status answered, or whose kept
    retry answered: _retry_answered): its workbook descriptor, kept retry and the version of the sheets it read, or
    None where no turn answered (none yet, or a conversation made before the turn store, 2026-12-16). A turn that
    answered nothing (failed, asked back, a chat reply) leaves the answer before it in view. A failed first attempt
    whose retry answered is answered, as every client draws it (web/public/lib/turn-renderer.js keptTurn) and as the
    store keeps it (TurnStore.record). Otherwise follow-ups would target an earlier answer."""
    cur.execute('SELECT analysis, retry, dataset_version FROM "chat"."conversation_turn" WHERE conversation_id = %s '
                "AND (status = %s OR retry #>> '{check,state}' = %s) ORDER BY seq DESC LIMIT 1",
                (conversation_id, "answered", _RETRIED))
    turn = cur.fetchone()
    return None if turn is None else (turn[0] or None, turn[1] or {}, turn[2])


def _shown_analysis(cur, conversation_id) -> str | None:
    """The id of the analysis the conversation's last answer showed: its kept retry's workbook where the retry answered
    with one, else its turn's own; None where no turn answered or the answer saved no workbook."""
    turn = _last_answered_turn(cur, conversation_id)
    if turn is None:
        return None
    analysis, retry, _read = turn
    if _retry_answered(retry) and isinstance(retry.get("analysis"), dict):
        analysis = retry["analysis"]
    return analysis.get("analysis_id") if isinstance(analysis, dict) else None


def _answer_stale(cur, conversation_id, dataset_version) -> bool:
    """Whether the answer the conversation shows read an older version of its sheets than the one it stores. The
    answer shown is its last kept turn that answered (TurnStore, the highest seq with status answered): its kept
    retry's where the retry answered, else the turn's own. A turn that answered nothing (failed, asked back, a chat
    reply) leaves the answer before it in view: a refusal kept as a turn after another tab's sync said "in sync" over
    an answer read on the older sheets (Chrome, 2026-12-17 20:50Z). The answer carries the version of the sheets it read
    (engine/server.py ``dataset_version``: the version begin_analysis read under the conversation's lock, after the
    turn's own dataset ops), kept on its turn and on its retry, also where its workbook could not be saved; a turn kept
    before the version was carried has it in its workbook revision, and one with neither is never stale. Every change
    of the stored sheets and every dataset op moves the conversation's (sync_conversation_source, append_dataset_ops),
    so the store holds the fact itself. No other revision decides: not a retry kept for an earlier turn that completed
    after the last turn's answer, nor a doubled delivery's complete revision no turn names, nor a revision that did not
    complete (one a refused delivery left: _withdraw) (the Accuracy review, 2026-12-17). Every answered turn kept on
    2026-12-17 named a workbook, composed and world answers included (800 of 800, and 10 of 10 retries): an earlier
    rule that called a composed answer one that read no sheet had no such answer to read. A conversation with no
    answered turn kept (made before the turn store, 2026-12-16) shows its latest completed revision's answer. The page
    carried a hash of the source its answer read in its saved snapshot, taken from a record its tab kept across
    conversations, and 75 of the gate account's 86 conversations held another conversation's hash, each offering
    "Answer is stale. Recalculate" (the eleventh outside review, 2026-12-17)."""
    turn = _last_answered_turn(cur, conversation_id)
    if turn is None:
        cur.execute('SELECT ar.dataset_version FROM "chat"."analysis_revision" ar '
                    'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                    'WHERE a.conversation_id = %s AND ar.status = %s '
                    'ORDER BY ar.completed_at DESC, ar.dataset_version DESC LIMIT 1', (conversation_id, "complete"))
        row = cur.fetchone()
        read = row[0] if row else None
    else:
        analysis, retry, read = turn
        # a retry that answered shows its own answer, where it says what it read (a version, or its workbook)
        if _retry_answered(retry) and (retry.get("dataset_version") is not None or retry.get("analysis")):
            analysis, read = retry.get("analysis"), retry.get("dataset_version")
        if read is None:
            read = _revision_version(cur, conversation_id, analysis)
    return read is not None and int(read) < int(dataset_version or 0)


def _revision_version(cur, conversation_id, analysis) -> int | None:
    """The version of the sheets a complete workbook revision was computed on, or None (no such revision)."""
    if not isinstance(analysis, dict) or not _ANALYSIS_ID_RE.fullmatch(str(analysis.get("analysis_id") or "")):
        return None
    cur.execute('SELECT ar.dataset_version FROM "chat"."analysis_revision" ar '
                'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                'WHERE a.conversation_id = %s AND ar.analysis_id = %s AND ar.revision = %s AND ar.status = %s',
                (conversation_id, analysis["analysis_id"], int(analysis.get("revision") or 0), "complete"))
    row = cur.fetchone()
    return row[0] if row else None


def _same_revision(a, b) -> bool:
    """Whether two workbook descriptors name one revision of one analysis."""
    return bool(a and b and a.get("analysis_id") == b.get("analysis_id") and int(a.get("revision") or 0) == int(b.get("revision") or 0))


def _later_revision(proposed, saved) -> bool:
    """Only compare revisions of the same workbook under the same logical turn key."""
    return bool(proposed and saved and proposed.get("analysis_id") == saved.get("analysis_id")
                and proposed.get("revision", 0) > saved.get("revision", 0))


class TurnStore:
    """Each settled turn of a chat, kept by the server when it settles (chat migration 14, ``chat.conversation_turn``):
    one row a turn, under the key its client made once for the question, in the order the turns settled, with the engine
    calls its read-as line is drawn from (chat migration 16, ``calls``). A reload, a
    second tab or another device reads the chat's turns here; the browser's snapshot keeps what the person was looking
    at, never which turns exist. The chat service records each turn of the web chat (orchestrator/server.py), and a
    retry's outcome beside the answer it retried, which each client revises its turn by (turn-renderer.js revisedTurn).
    The one way turns are kept and read: serving without Postgres (N3) moves this class, not its callers."""

    def record(self, user_id, conversation_id, key, turn) -> dict:
        """Keep one settled turn (engine/request_validation.py validate_turn_record). The same turn recorded again
        changes nothing; where a retry answered it since, it is refused as below, naming the turn and its retry, so its
        client draws the retry's answer as a reload does. Another write under a kept key replaces the turn only where it repairs a failed one that no
        retry answered, or answers with a later revision of the analysis the kept answer (or its retry's answer)
        opened; it keeps its place and drops the retry the earlier answer had. Any other, a late failure, an older
        revision, another question under the key, is refused ({"conflict": True, "turn": the turn kept, as ``turns``
        gives it}) and the kept answer stays: a failed second attempt delivered after the answer replaced it and cleared
        its retry (the outside review of 238f100d, 2026-12-16). The refusal names the kept turn so the client that sent
        the refused one draws the turn the server keeps: a request delivered twice drew the second run's reply while the
        first's was kept (the Chrome gate of 417f2d07, 2026-12-17). The refused write's workbook revision, which no turn
        keeps, is withdrawn (_withdraw): a follow-up revises the kept turn's workbook, and the conversation lists no
        analysis only the refused run made. An analysis the conversation holds no answered revision of is not named: a
        turn never points at a workbook that was not saved."""
        if not _ID_RE.fullmatch(conversation_id or ""):
            raise NotOwned("bad conversation id")
        conn = _pg()
        try:
            cur = conn.cursor()
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f"prereasoner-conversation-quota:{user_id}",))
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f"prereasoner-conversation:{conversation_id}",))
            cur.execute('SELECT 1 FROM "chat"."user_conversation" WHERE conversation_id = %s AND user_id = %s',
                        (conversation_id, user_id))
            if cur.fetchone() is None:
                raise NotOwned("conversation not found")
            analysis = turn.get("analysis")
            if analysis is not None:
                cur.execute('SELECT 1 FROM "chat"."analysis_revision" ar '
                            'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                            'WHERE a.conversation_id = %s AND ar.analysis_id = %s AND ar.revision = %s '
                            'AND ar.status = %s', (conversation_id, analysis["analysis_id"], analysis["revision"],
                                                   "complete"))
                if cur.fetchone() is None:
                    analysis = None
            question, status, reply = turn["question"], turn["status"], turn["reply"]
            encoded_analysis, encoded_mark = _encoded_turn(analysis), _encoded_turn(turn.get("check"))
            encoded_calls = _encoded_turn(turn.get("calls") or None)
            size = _turn_bytes(question, reply, encoded_analysis, encoded_mark, encoded_calls)
            cur.execute('SELECT seq, question, status, reply, analysis, mark, turn_bytes, retry, calls '
                        'FROM "chat"."conversation_turn" WHERE conversation_id = %s AND turn_key = %s FOR UPDATE',
                        (conversation_id, key))
            row = cur.fetchone()
            if row is not None:
                # A lost acknowledgement permits a replay, never a rollback. A new question needs
                # its own key. Only an advance beyond the effective revision may clear a retry.
                retry = row[7] or {}
                succeeded = _retry_answered(retry)
                same = (row[1], row[2], row[3], row[4] or None, row[5] or None) == (
                    question, status, reply, analysis, turn.get("check"))
                if same and not succeeded:
                    conn.commit()
                    return {"key": key, "seq": int(row[0]), "recorded": False}
                # The same turn again after a retry answered it is told the turn kept, its retry with it: its client
                # draws the retry's answer, as a reload does (the eleventh outside review, 2026-12-17).
                effective = retry.get("analysis") if succeeded else row[4]
                repaired = row[2] == "failed" and status != "failed" and not succeeded
                if same or row[1] != question or not (repaired or
                        (status == "answered" and _later_revision(analysis, effective))):
                    if analysis is not None and not _same_revision(analysis, row[4]) and not _same_revision(analysis, effective):
                        self._withdraw(cur, conversation_id, analysis)
                    conn.commit()
                    return {"key": key, "seq": int(row[0]), "recorded": False, "conflict": True,
                            "turn": {"key": key, "seq": int(row[0]), "question": row[1] or "", "status": row[2],
                                     "reply": row[3] or "", "analysis": row[4] or None, "check": row[5] or None,
                                     "retry": row[7] or None, "calls": row[8] or None}}
                _check_storage(cur, user_id, previous=int(row[6] or 0), replacement=size)
                cur.execute('UPDATE "chat"."conversation_turn" SET question = %s, status = %s, reply = %s, '
                            'analysis = %s::jsonb, mark = %s::jsonb, retry = NULL, calls = %s::jsonb, turn_bytes = %s, '
                            'dataset_version = %s, updated_at = now() WHERE conversation_id = %s AND turn_key = %s',
                            (question, status, reply, encoded_analysis, encoded_mark, encoded_calls, size,
                             turn.get("dataset_version"), conversation_id, key))
                seq = int(row[0])
            else:
                cur.execute('SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM "chat"."conversation_turn" '
                            'WHERE conversation_id = %s', (conversation_id,))
                count, last = cur.fetchone()
                if int(count or 0) >= MAX_TURNS_PER_CONVERSATION:
                    raise QuotaExceeded("conversation has too many turns")
                _check_storage(cur, user_id, replacement=size)
                seq = int(last or 0) + 1
                cur.execute('INSERT INTO "chat"."conversation_turn" (conversation_id, turn_key, seq, question, status, '
                            'reply, analysis, mark, calls, turn_bytes, dataset_version) '
                            'VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)',
                            (conversation_id, key, seq, question, status, reply, encoded_analysis, encoded_mark,
                             encoded_calls, size, turn.get("dataset_version")))
            cur.execute('UPDATE "chat"."conversation" SET last_active_at = now(), expires_at = %s '
                        'WHERE conversation_id = %s', (_expiry(user_id), conversation_id))
            conn.commit()
            return {"key": key, "seq": seq, "recorded": True}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _withdraw(cur, conversation_id, analysis):
        """The workbook revision of a turn write the store refused, which no turn keeps: it becomes failed, as a failed
        revision is (fail_analysis), and its analysis's latest revision is the last one still complete; an analysis left
        with no revision but failed ones is removed. A request delivered twice ran twice (orchestrator.py engine_job_id):
        the refused run's revision stayed the analysis's latest, so a follow-up revised the workbook no turn shows, and
        two runs that each created an analysis left the refused one listed beside the kept one as "<slug>_2" (the review
        of 583a6911, 2026-12-17). A revision a kept turn or retry of the conversation names is never withdrawn (a turn
        names its own run's revision, orchestrator.py settled_turn), and a revision begun on top of the refused one keeps
        the analysis as it is. Its workbook goes with it: no one can open a failed revision (load_analysis reads complete
        ones), and its bytes counted against the account's storage while its analysis stayed (the eleventh outside
        review, 2026-12-17)."""
        analysis_id, revision = analysis["analysis_id"], int(analysis["revision"])
        cur.execute('SELECT 1 FROM "chat"."conversation_turn" WHERE conversation_id = %s AND ('
                    "(analysis->>'analysis_id' = %s AND (analysis->>'revision')::int = %s) OR "
                    "(retry->'analysis'->>'analysis_id' = %s AND (retry->'analysis'->>'revision')::int = %s)) LIMIT 1",
                    (conversation_id, analysis_id, revision, analysis_id, revision))
        if cur.fetchone() is not None:
            return
        cur.execute('UPDATE "chat"."analysis_revision" SET status = %s, response = NULL, response_bytes = 0 '
                    'WHERE analysis_id = %s AND revision = %s AND status = %s', ("failed", analysis_id, revision, "complete"))
        cur.execute('SELECT revision, question FROM "chat"."analysis_revision" '
                    'WHERE analysis_id = %s AND status = %s ORDER BY revision DESC LIMIT 1', (analysis_id, "complete"))
        last = cur.fetchone()
        if last is None:
            cur.execute('DELETE FROM "chat"."analysis" a WHERE a.analysis_id = %s AND a.conversation_id = %s '
                        'AND NOT EXISTS (SELECT 1 FROM "chat"."analysis_revision" ar '
                        'WHERE ar.analysis_id = a.analysis_id AND ar.status <> %s)', (analysis_id, conversation_id, "failed"))
        else:
            cur.execute('UPDATE "chat"."analysis" SET latest_revision = %s, latest_question = %s, updated_at = now() '
                        'WHERE analysis_id = %s AND latest_revision = %s', (int(last[0]), last[1], analysis_id, revision))

    @staticmethod
    def _revision_order(cur, conversation_id, analysis):
        """A workbook revision's place among a turn's retries, from its own record: (the dataset version it was computed
        on, when it was completed, its analysis id, its revision); None when the conversation holds no such revision.
        The analysis id and revision only break a tie of the clock, the same way whichever write comes first."""
        cur.execute('SELECT ar.dataset_version, ar.completed_at FROM "chat"."analysis_revision" ar '
                    'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                    'WHERE a.conversation_id = %s AND ar.analysis_id = %s AND ar.revision = %s AND ar.status = %s',
                    (conversation_id, analysis.get("analysis_id"), analysis.get("revision"), "complete"))
        kept = cur.fetchone()
        return None if kept is None else (kept[0], kept[1], str(analysis.get("analysis_id")), int(analysis.get("revision") or 0))

    def record_retry(self, user_id, conversation_id, key, retry) -> dict:
        """Keep a turn's retry outcome beside the answer it retried. A turn the store does not hold (one from before
        turns were kept) keeps its retry in its client's snapshot only. A retry that answered is replaced only by one
        that answers with a later revision of its analysis (of the turn's own analysis where the kept retry named no
        workbook), and a retry of the analysis the turn or its retry opened only by a later revision of it: a late
        failure or an earlier retry is refused ({"conflict": True, "retry": the retry kept}), and so is a retry naming
        a workbook the conversation holds no complete revision of: kept without it, its answer was drawn on the first
        reading's workbook, and it barred the verified retry that followed (the outside review of 89e23b0c,
        2026-12-16). A retry with no workbook (the sheet cannot answer) is kept, and gives way to any retry that
        answers on the sheet as it is now (its revision of the conversation's current dataset version; of the turn's
        own analysis, a revision later than the turn's): with the chat's "kept", its client put the kept "cannot
        answer" in place of the verified answer it had just drawn (the outside review's probe of this change,
        2026-12-17), and an answer computed before a sync another tab made must not replace a "cannot answer" given
        after it. Two answers in workbooks of different analyses (a retry of a turn whose analysis a follow-up renamed
        answers in a new analysis), which no revision orders, go by their workbooks' own records: one on the current
        dataset version replaces one on an older; on the same version, current or not, the one completed later is the
        later, and a tie of the clock goes by analysis id and revision (the eleventh outside review, 2026-12-17: two
        answers on the sheet before a sync were kept in the order they were saved). Until the outside review of 417f2d07 (2026-12-17) the same version
        compared the new workbook's completion with the time the kept retry was saved, so two retries completed before
        either was saved kept whichever was saved first."""
        if not _ID_RE.fullmatch(conversation_id or ""):
            raise NotOwned("bad conversation id")
        conn = _pg()
        try:
            cur = conn.cursor()
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f"prereasoner-conversation-quota:{user_id}",))
            cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (f"prereasoner-conversation:{conversation_id}",))
            cur.execute('SELECT 1 FROM "chat"."user_conversation" WHERE conversation_id = %s AND user_id = %s',
                        (conversation_id, user_id))
            if cur.fetchone() is None:
                raise NotOwned("conversation not found")
            cur.execute('SELECT seq, question, reply, analysis, mark, turn_bytes, retry, calls '
                        'FROM "chat"."conversation_turn" WHERE conversation_id = %s AND turn_key = %s FOR UPDATE',
                        (conversation_id, key))
            row = cur.fetchone()
            if row is None:
                conn.commit()
                return {"key": key, "recorded": False}
            previous = row[6] or {}
            refused = {"key": key, "seq": int(row[0]), "recorded": False, "conflict": True, "retry": row[6] or None}
            analysis, order, current = retry.get("analysis"), None, False
            if analysis is not None:
                cur.execute('SELECT ar.completed_at, ar.dataset_version, c.dataset_version '
                            'FROM "chat"."analysis_revision" ar '
                            'JOIN "chat"."analysis" a ON a.analysis_id = ar.analysis_id '
                            'JOIN "chat"."conversation" c ON c.conversation_id = a.conversation_id '
                            'WHERE a.conversation_id = %s AND ar.analysis_id = %s AND ar.revision = %s '
                            'AND ar.status = %s', (conversation_id, analysis["analysis_id"], analysis["revision"],
                                                   "complete"))
                done = cur.fetchone()
                if done is None:
                    conn.commit()
                    return refused
                current = done[1] == done[2]
                order = (done[1], done[0], str(analysis["analysis_id"]), int(analysis["revision"]))
            if previous == retry:
                conn.commit()
                return {"key": key, "seq": int(row[0]), "recorded": False}
            settled = _retry_answered(previous)
            updated = _retry_answered(retry)
            prior = (previous.get("analysis") or row[3]) if settled else row[3]
            proposed = retry.get("analysis")
            comparable = proposed and prior and proposed.get("analysis_id") == prior.get("analysis_id")
            if settled and not previous.get("analysis"):
                later = bool(proposed) and current and (not comparable or _later_revision(proposed, prior))
            elif comparable:
                later = _later_revision(proposed, prior)
            elif settled:
                # By both workbooks' own records, the sheet's version first: whether the new one is on the current
                # sheet decides only where the kept workbook is gone (the eleventh outside review, 2026-12-17: two
                # answers on the sheet before a sync were kept in the order they were saved).
                kept = self._revision_order(cur, conversation_id, previous["analysis"])
                later = bool(proposed) and (current if kept is None else order > kept)
            else:
                later = True
            if (settled and not updated) or not later:
                conn.commit()
                return refused
            encoded_retry = _encoded_turn(retry)
            size = _turn_bytes(row[1] or "", row[2] or "", _encoded_turn(row[3] or None), _encoded_turn(row[4] or None),
                               encoded_retry, _encoded_turn(row[7] or None))
            _check_storage(cur, user_id, previous=int(row[5] or 0), replacement=size)
            cur.execute('UPDATE "chat"."conversation_turn" SET retry = %s::jsonb, turn_bytes = %s, updated_at = now() '
                        'WHERE conversation_id = %s AND turn_key = %s', (encoded_retry, size, conversation_id, key))
            conn.commit()
            return {"key": key, "seq": int(row[0]), "recorded": True}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def turns(self, user_id, conversation_id) -> dict:
        """The chat's kept turns in the order they settled ({key, seq, question, status, reply, analysis, check,
        retry, calls}), with the hash of the sheets the conversation stores and the store's word on whether the answer it
        shows is stale (_answer_stale): {turns, source_hash, stale}. A page reloaded in the tab that held the chat
        compares the hash with the copy of the sheets it holds and reads the store's when they differ (workbook.js
        run): a reload drew the tab's own older copy as current after another tab had synced newer sheets (Chrome,
        2026-12-17). NotOwned when the conversation is absent or another user's."""
        if not _ID_RE.fullmatch(conversation_id or ""):
            raise NotOwned("bad conversation id")
        conn = _pg()
        try:
            cur = conn.cursor()
            cur.execute('SELECT 1 FROM "chat"."user_conversation" WHERE conversation_id = %s AND user_id = %s',
                        (conversation_id, user_id))
            if cur.fetchone() is None:
                raise NotOwned("conversation not found")
            turns = _turn_rows(cur, conversation_id)
            if is_api_principal(user_id):
                _without_retired(cur, conversation_id, turns)
            cur.execute('SELECT c.source_hash, c.dataset_version FROM "chat"."conversation" c '
                        'WHERE c.conversation_id = %s', (conversation_id,))
            source = cur.fetchone()
            if source is None:
                raise NotOwned("conversation not found")
            stale = _answer_stale(cur, conversation_id, source[1])
            conn.commit()
            return {"turns": turns, "source_hash": source[0] or "", "stale": stale}
        finally:
            conn.close()


TURNS = TurnStore()


def cleanup_expired_conversations(*, limit=500, now=None) -> int:
    """Delete expired conversation schemas and metadata in one bounded transaction."""
    limit = max(1, min(int(limit), 5000))
    current = now or datetime.now(timezone.utc)
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            cur.execute('SELECT conversation_id FROM "chat"."conversation" '
                        'WHERE expires_at <= %s ORDER BY expires_at LIMIT %s FOR UPDATE SKIP LOCKED',
                        (current, limit))
            ids = [row[0] for row in cur.fetchall() if _ID_RE.fullmatch(row[0] or "")]
            for cid in ids:
                cur.execute('DELETE FROM "chat"."user_conversation" WHERE conversation_id = %s', (cid,))
                cur.execute('DELETE FROM "chat"."conversation" WHERE conversation_id = %s', (cid,))
                cur.execute('DROP SCHEMA IF EXISTS "%s" CASCADE' % cid)
            conn.commit()
            return len(ids)
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()
