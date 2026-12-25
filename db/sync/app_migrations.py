"""Admin-run migrations for application-owned database schemas.

Serving requests must not create or alter shared application tables.  Fresh databases
get the base schema from ``db/init.sql``; this command applies forward-only upgrades
before a non-superuser serving role is allowed to connect.
"""
from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass

from db.sync._conn import connect


@dataclass(frozen=True)
class ApplicationMigration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        payload = "\n-- statement --\n".join(
            statement.strip() for statement in self.statements
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


CHAT_MIGRATIONS = (
    ApplicationMigration(
        1,
        "conversation_state",
        (
            'ALTER TABLE "chat"."conversation" '
            'ADD COLUMN IF NOT EXISTS state jsonb',
        ),
    ),
    ApplicationMigration(
        2,
        "distributed_request_budgets",
        (
            """
            CREATE TABLE IF NOT EXISTS "chat"."request_usage" (
              period text NOT NULL CHECK (period IN ('minute', 'day')),
              bucket_start timestamptz NOT NULL,
              subject_key text NOT NULL,
              operation text NOT NULL,
              request_count integer NOT NULL CHECK (request_count > 0),
              PRIMARY KEY (period, bucket_start, subject_key, operation)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS "chat"."request_lease" (
              lease_id text PRIMARY KEY,
              subject_key text NOT NULL,
              operation text NOT NULL,
              expires_at timestamptz NOT NULL
            )
            """,
            'CREATE INDEX IF NOT EXISTS "ix_request_lease_active" '
            'ON "chat"."request_lease" (operation, expires_at)',
        ),
    ),
    ApplicationMigration(
        3,
        "conversation_storage_lifecycle",
        (
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS source_bytes bigint NOT NULL DEFAULT 0',
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS state_bytes bigint NOT NULL DEFAULT 0',
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS last_active_at timestamptz NOT NULL DEFAULT now()',
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS expires_at timestamptz',
            'UPDATE "chat"."conversation" SET source_bytes = COALESCE(octet_length(tables::text), 0), '
            'state_bytes = CASE WHEN state IS NULL THEN 0 ELSE octet_length(state::text) END, '
            'expires_at = COALESCE(expires_at, created_at + interval \'90 days\')',
            'ALTER TABLE "chat"."conversation" ALTER COLUMN expires_at SET NOT NULL',
            'ALTER TABLE "chat"."conversation" ALTER COLUMN expires_at '
            'SET DEFAULT (now() + interval \'90 days\')',
            'CREATE INDEX IF NOT EXISTS ix_chat_conversation_expiry ON "chat"."conversation" (expires_at)',
            'ALTER TABLE "chat"."conversation" DROP CONSTRAINT IF EXISTS chat_conversation_id_shape',
            'ALTER TABLE "chat"."conversation" ADD CONSTRAINT chat_conversation_id_shape '
            "CHECK (conversation_id ~ '^c_[0-9a-f]{32}$')",
            'ALTER TABLE "chat"."conversation" DROP CONSTRAINT IF EXISTS chat_conversation_source_bytes_nonnegative',
            'ALTER TABLE "chat"."conversation" ADD CONSTRAINT chat_conversation_source_bytes_nonnegative CHECK (source_bytes >= 0)',
            'ALTER TABLE "chat"."conversation" DROP CONSTRAINT IF EXISTS chat_conversation_state_bytes_nonnegative',
            'ALTER TABLE "chat"."conversation" ADD CONSTRAINT chat_conversation_state_bytes_nonnegative CHECK (state_bytes >= 0)',
        ),
    ),
    ApplicationMigration(
        4,
        "conversation_dataset_ops",
        (
            # The append-only dataset-semantics op log (engine/dataset_semantics.py): conversation
            # claims about the user's own measures ("this is in euros"), replayed per request into
            # effective metadata. jsonb so a support read can inspect it; the ENGINE is the only
            # writer and appends through engine.conversations.append_dataset_ops.
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS dataset_ops jsonb',
        ),
    ),
    ApplicationMigration(
        5,
        "named_analysis_workbooks",
        (
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS source_hash text',
            'ALTER TABLE "chat"."conversation" DROP CONSTRAINT IF EXISTS chat_conversation_source_hash_shape',
            'ALTER TABLE "chat"."conversation" ADD CONSTRAINT chat_conversation_source_hash_shape '
            "CHECK (source_hash IS NULL OR source_hash ~ '^[0-9a-f]{64}$')",
            'ALTER TABLE "chat"."conversation" ADD COLUMN IF NOT EXISTS dataset_version bigint NOT NULL DEFAULT 1',
            'ALTER TABLE "chat"."conversation" DROP CONSTRAINT IF EXISTS chat_conversation_dataset_version_positive',
            'ALTER TABLE "chat"."conversation" ADD CONSTRAINT chat_conversation_dataset_version_positive '
            'CHECK (dataset_version > 0)',
            """
            CREATE TABLE IF NOT EXISTS "chat"."analysis" (
              analysis_id text PRIMARY KEY
                CONSTRAINT chat_analysis_id_shape CHECK (analysis_id ~ '^a_[0-9a-f]{32}$'),
              conversation_id text NOT NULL REFERENCES "chat"."conversation"(conversation_id)
                ON DELETE CASCADE,
              slug text NOT NULL
                CONSTRAINT chat_analysis_slug_shape CHECK (slug ~ '^[a-z][a-z0-9_]{0,39}$'),
              latest_question text NOT NULL DEFAULT '',
              latest_revision integer NOT NULL DEFAULT 0
                CONSTRAINT chat_analysis_revision_nonnegative CHECK (latest_revision >= 0),
              stale boolean NOT NULL DEFAULT false,
              created_at timestamptz NOT NULL DEFAULT now(),
              updated_at timestamptz NOT NULL DEFAULT now(),
              UNIQUE (conversation_id, slug)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS "chat"."analysis_revision" (
              analysis_id text NOT NULL REFERENCES "chat"."analysis"(analysis_id) ON DELETE CASCADE,
              revision integer NOT NULL CHECK (revision > 0),
              action text NOT NULL CHECK (action IN ('create', 'modify')),
              question text NOT NULL,
              status text NOT NULL CHECK (status IN ('pending', 'complete', 'failed')),
              input_hash text NOT NULL
                CONSTRAINT chat_analysis_revision_input_hash_shape
                CHECK (input_hash ~ '^[0-9a-f]{64}$'),
              dataset_version bigint NOT NULL CHECK (dataset_version > 0),
              response jsonb,
              response_bytes bigint NOT NULL DEFAULT 0 CHECK (response_bytes >= 0),
              created_at timestamptz NOT NULL DEFAULT now(),
              completed_at timestamptz,
              PRIMARY KEY (analysis_id, revision)
            )
            """,
            'CREATE INDEX IF NOT EXISTS ix_chat_analysis_conversation '
            'ON "chat"."analysis" (conversation_id, updated_at DESC)',
            """
            CREATE TABLE IF NOT EXISTS "chat"."working_table" (
              conversation_id text NOT NULL REFERENCES "chat"."conversation"(conversation_id)
                ON DELETE CASCADE,
              table_name text NOT NULL,
              content_hash text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
              row_count integer NOT NULL CHECK (row_count >= 0),
              updated_at timestamptz NOT NULL DEFAULT now(),
              PRIMARY KEY (conversation_id, table_name)
            )
            """,
        ),
    ),
    ApplicationMigration(
        6,
        "google_sheets_sidebar_sessions",
        (
            """
            CREATE TABLE IF NOT EXISTS "chat"."sheet_session" (
              user_id text NOT NULL REFERENCES "chat"."user_profile"(user_id) ON DELETE CASCADE,
              spreadsheet_id text NOT NULL
                CONSTRAINT chat_sheet_session_spreadsheet_id_shape
                CHECK (spreadsheet_id ~ '^[A-Za-z0-9_-]{10,256}$'),
              conversation_id text,
              sidebar_state jsonb,
              state_bytes bigint NOT NULL DEFAULT 0
                CONSTRAINT chat_sheet_session_state_bytes_nonnegative CHECK (state_bytes >= 0),
              created_at timestamptz NOT NULL DEFAULT now(),
              updated_at timestamptz NOT NULL DEFAULT now(),
              expires_at timestamptz NOT NULL DEFAULT (now() + interval '90 days'),
              PRIMARY KEY (user_id, spreadsheet_id),
              FOREIGN KEY (user_id, conversation_id)
                REFERENCES "chat"."user_conversation"(user_id, conversation_id) ON DELETE CASCADE
            )
            """,
            'CREATE INDEX IF NOT EXISTS ix_chat_sheet_session_conversation '
            'ON "chat"."sheet_session" (conversation_id)',
            'CREATE INDEX IF NOT EXISTS ix_chat_sheet_session_expiry '
            'ON "chat"."sheet_session" (expires_at)',
        ),
    ),
    ApplicationMigration(
        7,
        "google_sheets_spreadsheet_id_constraint",
        (
            'ALTER TABLE "chat"."sheet_session" '
            'DROP CONSTRAINT chat_sheet_session_spreadsheet_id_shape',
            'ALTER TABLE "chat"."sheet_session" '
            'ADD CONSTRAINT chat_sheet_session_spreadsheet_id_shape '
            "CHECK (char_length(spreadsheet_id) BETWEEN 10 AND 256 "
            "AND spreadsheet_id ~ '^[A-Za-z0-9_-]+$')",
        ),
    ),
    ApplicationMigration(
        8,
        "excel_document_sessions",
        (
            'ALTER TABLE "chat"."sheet_session" ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT \'sheets\'',
            'ALTER TABLE "chat"."sheet_session" DROP CONSTRAINT IF EXISTS chat_sheet_session_host_shape',
            'ALTER TABLE "chat"."sheet_session" ADD CONSTRAINT chat_sheet_session_host_shape '
            "CHECK (host IN ('sheets', 'excel'))",
        ),
    ),
    ApplicationMigration(
        9,
        "stable_firebase_account_principal",
        (
            """
            CREATE TABLE IF NOT EXISTS "chat"."auth_principal" (
              firebase_uid text PRIMARY KEY CHECK (length(firebase_uid) BETWEEN 1 AND 128),
              principal_id text NOT NULL UNIQUE CHECK (length(principal_id) BETWEEN 1 AND 256),
              created_at timestamptz NOT NULL DEFAULT now()
            )
            """,
        ),
    ),
    ApplicationMigration(
        10,
        "host_scoped_spreadsheet_sessions",
        (
            'ALTER TABLE "chat"."sheet_session" '
            'DROP CONSTRAINT IF EXISTS sheet_session_pkey',
            'ALTER TABLE "chat"."sheet_session" '
            'ADD CONSTRAINT sheet_session_pkey PRIMARY KEY (user_id, host, spreadsheet_id)',
        ),
    ),
    ApplicationMigration(
        11,
        "durable_request_replay",
        (
            '''CREATE TABLE IF NOT EXISTS chat.request_job (
                route text NOT NULL, subject_key text NOT NULL, job_id text NOT NULL,
                payload_hash text NOT NULL, lease_owner text NOT NULL,
                lease_until timestamptz NOT NULL, response jsonb,
                expires_at timestamptz NOT NULL DEFAULT (now()+interval '1 day'),
                PRIMARY KEY(route,subject_key,job_id)
            )''',
            'CREATE INDEX IF NOT EXISTS ix_request_job_expiry ON chat.request_job(expires_at)',
        ),
    ),
    ApplicationMigration(
        12,
        "prepared_tables",
        (
            # What one version of a conversation's table needs from the knowledgebase, computed once
            # (engine/prepared.py): derived data, rebuilt when missing, deleted with its conversation.
            '''CREATE TABLE IF NOT EXISTS "chat"."prepared_table" (
                conversation_id text NOT NULL REFERENCES "chat"."conversation"(conversation_id) ON DELETE CASCADE,
                table_key text NOT NULL CHECK (table_key ~ '^[0-9a-f]{64}$'),
                preparation_version text NOT NULL,
                record bytea NOT NULL,
                record_bytes integer NOT NULL CHECK (record_bytes >= 0),
                prepared_at timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY (conversation_id, table_key)
            )''',
        ),
    ),
    ApplicationMigration(
        13,
        "api_usage",
        (
            # The questions each API key was answered, by month (engine/api_usage.py): the billing record, kept
            # when the key's conversations lapse.
            '''CREATE TABLE IF NOT EXISTS "chat"."api_usage" (
                principal text NOT NULL CHECK (principal LIKE 'api:%'),
                month date NOT NULL CHECK (month = date_trunc('month', month)::date),
                questions integer NOT NULL CHECK (questions > 0),
                PRIMARY KEY (principal, month)
            )''',
        ),
    ),
    ApplicationMigration(
        14,
        "conversation_turn",
        (
            # Each settled turn of a chat, kept by the server when it settles (engine/conversations.py TurnStore):
            # idempotent by the turn's key, which its client makes once for the question; the browser's snapshot keeps
            # what the person was looking at, never which turns exist.
            '''CREATE TABLE IF NOT EXISTS "chat"."conversation_turn" (
                conversation_id text NOT NULL REFERENCES "chat"."conversation"(conversation_id) ON DELETE CASCADE,
                turn_key text NOT NULL CONSTRAINT chat_conversation_turn_key_shape
                  CHECK (turn_key ~ '^[A-Za-z0-9_-]{8,64}$'),
                seq integer NOT NULL CHECK (seq > 0),
                question text NOT NULL,
                status text NOT NULL CHECK (status IN ('answered', 'clarified', 'failed', 'chat')),
                reply text NOT NULL DEFAULT '',
                analysis jsonb,
                mark jsonb,
                retry jsonb,
                turn_bytes bigint NOT NULL DEFAULT 0 CHECK (turn_bytes >= 0),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY (conversation_id, turn_key),
                UNIQUE (conversation_id, seq)
            )''',
        ),
    ),
    ApplicationMigration(
        15,
        "turn_dataset_version",
        (
            # The version of the conversation's sheets each kept answer read (engine/server.py dataset_version), which
            # decides whether the answer shown is stale (engine/conversations.py _answer_stale); a turn kept before it
            # names none. Nullable with no default: adding it rewrites no row.
            '''ALTER TABLE "chat"."conversation_turn" ADD COLUMN IF NOT EXISTS dataset_version integer
                CONSTRAINT chat_conversation_turn_dataset_version_positive CHECK (dataset_version > 0)''',
        ),
    ),
    ApplicationMigration(
        16,
        "turn_calls",
        (
            # Each kept turn's engine calls ([{jobId, question, read_as}], as a kept retry has its own), which a client
            # draws the answer's read-as line from: a chat opened again in the sidebar or the task pane drew every earlier
            # answer without it. An answer kept before this takes its line from the workbook it saved (2,512 answers in
            # production, 2 s, 2026-12-25); one whose workbook holds no line has none.
            '''ALTER TABLE "chat"."conversation_turn" ADD COLUMN IF NOT EXISTS calls jsonb''',
            '''UPDATE "chat"."conversation_turn" t
                SET calls = held.calls, turn_bytes = t.turn_bytes + octet_length(held.calls::text)
                FROM (SELECT ar.analysis_id, ar.revision, jsonb_build_array(jsonb_build_object(
                          'question', ar.question, 'read_as', ar.response->>'read_as')) AS calls
                      FROM "chat"."analysis_revision" ar WHERE ar.response->>'read_as' <> '') held
                WHERE t.calls IS NULL AND held.analysis_id = t.analysis->>'analysis_id'
                  AND held.revision = (t.analysis->>'revision')::int''',
        ),
    ),
)

# Legacy compatibility functions from the former request-time Wikidata fill path.
# Their SQL is retained because migration checksums are immutable. New bootstrap
# code revokes runtime EXECUTE; only offline synchronization may write shared facts.
_LAZY_ENSURE_TABLE = """
CREATE OR REPLACE FUNCTION knowledgebase.lazy_ensure_table(label text, cols text[])
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  coldefs text := '';
  c text;
BEGIN
  IF label IS NULL OR label = '' OR length(label) > 63 THEN
    RAISE EXCEPTION 'invalid lazy table label';
  END IF;
  FOREACH c IN ARRAY coalesce(cols, ARRAY[]::text[]) LOOP
    IF c IS NULL OR c = '' OR length(c) > 63 OR c IN ('qid', 'name') THEN
      RAISE EXCEPTION 'invalid lazy column: %', coalesce(c, '<null>');
    END IF;
    coldefs := coldefs || format(', %I TEXT', c);
  END LOOP;
  EXECUTE format(
    'CREATE TABLE IF NOT EXISTS knowledgebase.%I (qid TEXT PRIMARY KEY, name TEXT%s)',
    label, coldefs);
END
$fn$
"""

# ON CONFLICT (qid) is a structural guard as well as idempotence: only the
# entity-shaped lazy tables (qid PRIMARY KEY) have that arbiter, so the function
# cannot be aimed at curated non-entity tables such as exchange_rate or "words".
_LAZY_UPSERT_ENTITY = """
CREATE OR REPLACE FUNCTION knowledgebase.lazy_upsert_entity(label text, cols text[], vals text[])
RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
  collist text;
  sellist text;
BEGIN
  IF label IS NULL OR label = '' OR length(label) > 63 THEN
    RAISE EXCEPTION 'invalid lazy table label';
  END IF;
  IF cols IS NULL OR vals IS NULL OR array_length(cols, 1) IS NULL
     OR array_length(cols, 1) <> array_length(vals, 1)
     OR array_position(cols, 'qid') IS NULL THEN
    RAISE EXCEPTION 'lazy entity rows need matching cols/vals including qid';
  END IF;
  SELECT string_agg(format('%I', t.c), ', '), string_agg(format('($1)[%s]', t.i), ', ')
    INTO collist, sellist
    FROM unnest(cols) WITH ORDINALITY AS t(c, i);
  EXECUTE format(
    'INSERT INTO knowledgebase.%I (%s) SELECT %s ON CONFLICT (qid) DO NOTHING',
    label, collist, sellist) USING vals;
END
$fn$
"""

_LAZY_REGISTER_WORD = """
CREATE OR REPLACE FUNCTION knowledgebase.lazy_register_word(
  surface text, canonical text, wtype text, norm text, embedding text, qid text)
RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
  INSERT INTO knowledgebase."words"(surface, canonical, type, norm, embedding, qid)
  VALUES ($1, $2, $3, $4, $5::public.vector, $6)
  ON CONFLICT DO NOTHING
$fn$
"""

_SCHEDULE_TABLE = """
CREATE TABLE IF NOT EXISTS knowledgebase."schedule" (
  table_name        text PRIMARY KEY,
  source            text NOT NULL,
  source_schema     text,
  cadence_hours     integer,
  note              text,
  last_refreshed_at timestamptz,
  last_release_id   text,
  row_count         bigint,
  recorded_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT schedule_cadence_positive CHECK (cadence_hours IS NULL OR cadence_hours > 0)
)
"""

# db/init.sql declares this index; deployed databases seeded before it was added never got one on
# norm at all, and nothing reconciled the difference: production was measured serving every
# resolution lookup as a parallel sequential scan of the whole 790 MB words heap (~0.5 s each,
# ~10 per request). norm LEADS (see the init.sql comment): the serving shapes constrain type
# positively, negatively, or not at all, and on PostgreSQL 16 only a norm-leading index can seek
# for all of them. A fresh database gets the index from init.sql; this migration brings an existing
# one into line, and tests/test_app_migrations.py:test_words_index_migration_and_base_schema_agree
# keeps the two declarations from drifting apart again.
#
# Deliberately NOT `CONCURRENTLY`: migrations run inside one admin transaction, where PostgreSQL
# forbids it. A plain build takes a SHARE lock — serving reads are unaffected, the nightly sync's
# writes block until it completes. For a large live database, build it out-of-band with
# CREATE INDEX CONCURRENTLY first (verify indisvalid) and let this recording run become a no-op.
_WORDS_NORM_TYPE_INDEX = """
CREATE INDEX IF NOT EXISTS ix_words_norm_type ON knowledgebase."words"(norm, type)
"""

# The qid -> canonical label lookup (engine/entities.py:_qid_labels) filters on qid alone. No index led with qid,
# so PostgreSQL walked all of ix_words_type_qid for it: 431 ms for 12 qids, and 75 production statements over
# 0.2 s in a week, up to 6.1 s (2026-10-27). Not CONCURRENTLY, for the reason given above.
_WORDS_QID_INDEX = """
CREATE INDEX IF NOT EXISTS ix_words_qid ON knowledgebase."words"(qid)
"""

KNOWLEDGEBASE_MIGRATIONS = (
    ApplicationMigration(
        1,
        "lazy_fill_definer_functions",
        (
            _LAZY_ENSURE_TABLE,
            _LAZY_UPSERT_ENTITY,
            _LAZY_REGISTER_WORD,
            "REVOKE ALL ON FUNCTION knowledgebase.lazy_ensure_table(text, text[]) FROM PUBLIC",
            "REVOKE ALL ON FUNCTION knowledgebase.lazy_upsert_entity(text, text[], text[]) FROM PUBLIC",
            "REVOKE ALL ON FUNCTION knowledgebase.lazy_register_word(text, text, text, text, text, text) "
            "FROM PUBLIC",
        ),
    ),
    ApplicationMigration(
        2,
        "maintenance_schedule",
        (_SCHEDULE_TABLE,),
    ),
    ApplicationMigration(
        3,
        "words_norm_type_index",
        (_WORDS_NORM_TYPE_INDEX,),
    ),
    ApplicationMigration(
        4,
        "words_qid_index",
        (_WORDS_QID_INDEX,),
    ),
)


def _migrate(conn, schema: str, required_tables: tuple[str, ...], migrations) -> tuple[int, ...]:
    """Apply one schema's pending migrations in one admin transaction.

    The schema and its base tables must already exist (``db/init.sql`` for chat, the
    seed sync for knowledgebase).  Failing here is deliberate: it prevents a partial
    application bootstrap from being mistaken for a ready serving database.
    """
    cur = conn.cursor()
    try:
        cur.execute("SELECT to_regnamespace(%s)", (schema,))
        if cur.fetchone()[0] is None:
            raise RuntimeError(f"{schema} schema is missing; seed the database first")
        cur.execute(
            "SELECT " + ", ".join("to_regclass(%s)" for _ in required_tables),
            [f"{schema}.{table}" for table in required_tables],
        )
        if any(item is None for item in cur.fetchone()):
            raise RuntimeError(f"{schema} tables are missing; seed the database first")

        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"prereasoner-application-migration:{schema}",))
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS "{schema}"."schema_migration" (
              version integer PRIMARY KEY,
              name text NOT NULL UNIQUE,
              checksum text NOT NULL,
              applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute(f'SELECT version, name, checksum FROM "{schema}"."schema_migration"')
        applied = {int(version): (name, checksum) for version, name, checksum in cur.fetchall()}
        known_versions = {migration.version for migration in migrations}
        unknown = set(applied) - known_versions
        if unknown:
            raise ValueError(f"{schema} database has unknown migrations {sorted(unknown)}")

        completed = []
        for migration in migrations:
            previous = applied.get(migration.version)
            if previous:
                if previous != (migration.name, migration.checksum):
                    raise ValueError(
                        f"{schema} migration {migration.version} checksum/name drift"
                    )
                continue
            for statement in migration.statements:
                cur.execute(statement)
            cur.execute(
                f'INSERT INTO "{schema}"."schema_migration"(version,name,checksum) '
                "VALUES (%s,%s,%s)",
                (migration.version, migration.name, migration.checksum),
            )
            completed.append(migration.version)
        conn.commit()
        return tuple(completed)
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def pending_migrations(conn) -> list[str]:
    """The migrations this code needs that the database has not applied, as `schema vN:name`.

    The serving engine reads this before it accepts traffic (`engine/server.py`): an image whose code
    needed chat migration 11 served a database still at 10, and every chat question failed on the
    missing table for ten hours (2026-10-04). A ledger row whose name or checksum differs counts as
    pending, exactly as `_migrate` treats drift."""
    pending = []
    cur = conn.cursor()
    try:
        for schema, migrations in (("chat", CHAT_MIGRATIONS), ("knowledgebase", KNOWLEDGEBASE_MIGRATIONS)):
            cur.execute("SELECT to_regclass(%s)", (f"{schema}.schema_migration",))
            applied = {}
            if cur.fetchone()[0] is not None:
                cur.execute(f'SELECT version, name, checksum FROM "{schema}"."schema_migration"')
                applied = {int(version): (name, checksum) for version, name, checksum in cur.fetchall()}
            pending.extend(f"{schema} v{migration.version}:{migration.name}" for migration in migrations
                           if applied.get(migration.version) != (migration.name, migration.checksum))
    finally:
        cur.close()
    return pending


def migrate_chat(conn) -> tuple[int, ...]:
    return _migrate(conn, "chat", ("user_profile", "conversation", "user_conversation"),
                    CHAT_MIGRATIONS)


def migrate_knowledgebase(conn) -> tuple[int, ...]:
    return _migrate(conn, "knowledgebase", ("words", "types"), KNOWLEDGEBASE_MIGRATIONS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="list application migrations without writing")
    args = parser.parse_args()
    if args.dry_run:
        for schema, migrations in (("chat", CHAT_MIGRATIONS),
                                   ("knowledgebase", KNOWLEDGEBASE_MIGRATIONS)):
            for migration in migrations:
                print(f"{schema}: v{migration.version}:{migration.name}")
        return

    conn = connect()
    try:
        for schema, migrate in (("chat", migrate_chat), ("knowledgebase", migrate_knowledgebase)):
            applied = migrate(conn)
            print(f"{schema}: applied {list(applied) if applied else 'none'}", flush=True)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
