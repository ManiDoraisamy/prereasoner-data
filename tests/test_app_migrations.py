"""Hermetic tests for admin-owned application schema migrations."""
from __future__ import annotations

import pathlib
import re
import sys

from db.reference_grants import (
    _CHAT_TABLES,
    _LEGACY_LAZY_FILL_FUNCTIONS,
    apply_shared_read_boundary,
    harden_runtime_role,
)
from db.sync.app_migrations import (
    CHAT_MIGRATIONS,
    KNOWLEDGEBASE_MIGRATIONS,
    migrate_chat,
    migrate_knowledgebase,
)
from engine import conversations


class _Cursor:
    def __init__(self):
        self.ledgers = {}                       # schema -> [(version, name, checksum)]
        self.one = None
        self.rows = []
        self.statements = []

    def execute(self, statement, params=None):
        text = str(statement)
        self.statements.append((text, params))
        if "to_regnamespace" in text:
            self.one = (params[0],)
        elif "to_regclass" in text:
            self.one = tuple(params)
        elif "SELECT pg_advisory_xact_lock" in text:
            self.one = (None,)
        else:
            ledger = re.search(r'"([a-z]+)"\."schema_migration"', text)
            if ledger and text.startswith("SELECT version"):
                self.rows = list(self.ledgers.get(ledger.group(1), []))
            elif ledger and text.startswith("INSERT INTO"):
                self.ledgers.setdefault(ledger.group(1), []).append(tuple(params))

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class _Connection:
    def __init__(self):
        self.cursor_value = _Cursor()
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cursor_value

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_chat_migration_is_admin_run_and_idempotent():
    assert [migration.version for migration in CHAT_MIGRATIONS] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
    assert CHAT_MIGRATIONS[0].name == "conversation_state"
    connection = _Connection()
    assert migrate_chat(connection) == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)
    assert migrate_chat(connection) == ()
    assert connection.commits == 2 and connection.rollbacks == 0
    assert any("ALTER TABLE \"chat\".\"conversation\"" in statement
               for statement, _ in connection.cursor_value.statements)
    lifecycle = CHAT_MIGRATIONS[2]
    assert lifecycle.name == "conversation_storage_lifecycle"
    joined = "\n".join(lifecycle.statements)
    for column in ("source_bytes", "state_bytes", "last_active_at", "expires_at"):
        assert column in joined
    assert "ix_chat_conversation_expiry" in joined
    assert "chat_conversation_id_shape" in joined
    assert "SET DEFAULT" in joined
    analyses = CHAT_MIGRATIONS[4]
    assert analyses.name == "named_analysis_workbooks"
    analysis_ddl = "\n".join(analyses.statements)
    for table in ('"chat"."analysis"', '"chat"."analysis_revision"',
                  '"chat"."working_table"'):
        assert table in analysis_ddl
        assert table in pathlib.Path("db/init.sql").read_text(encoding="utf-8")
    init = pathlib.Path("db/init.sql").read_text(encoding="utf-8")
    for column in ("source_hash", "dataset_version", "input_hash"):
        assert column in analysis_ddl and column in init
    sessions = CHAT_MIGRATIONS[5]
    assert sessions.name == "google_sheets_sidebar_sessions"
    session_ddl = "\n".join(sessions.statements)
    for field in ("spreadsheet_id", "conversation_id", "sidebar_state", "expires_at"):
        assert field in session_ddl
    assert '"chat"."sheet_session"' in init
    constraint_fix = CHAT_MIGRATIONS[6]
    assert constraint_fix.name == "google_sheets_spreadsheet_id_constraint"
    assert "char_length(spreadsheet_id) BETWEEN 10 AND 256" in "\n".join(constraint_fix.statements)
    assert "char_length(spreadsheet_id) BETWEEN 10 AND 256" in init
    excel_sessions = CHAT_MIGRATIONS[7]
    assert excel_sessions.name == "excel_document_sessions"
    assert "host IN ('sheets', 'excel')" in "\n".join(excel_sessions.statements)
    assert "host text NOT NULL DEFAULT 'sheets'" in init
    principal = CHAT_MIGRATIONS[8]
    assert principal.name == "stable_firebase_account_principal"
    assert '"chat"."auth_principal"' in "\n".join(principal.statements)
    assert '"chat"."auth_principal"' in init
    host_sessions = CHAT_MIGRATIONS[9]
    assert host_sessions.name == "host_scoped_spreadsheet_sessions"
    assert "PRIMARY KEY (user_id, host, spreadsheet_id)" in "\n".join(host_sessions.statements)
    assert "PRIMARY KEY (user_id, host, spreadsheet_id)" in init
    # A conversation's table preparations (engine/prepared.py) go with it, and the serving role reads and
    # writes them.
    preparations = CHAT_MIGRATIONS[11]
    assert preparations.name == "prepared_tables"
    preparation_ddl = "\n".join(preparations.statements)
    assert '"chat"."prepared_table"' in preparation_ddl and "ON DELETE CASCADE" in preparation_ddl
    assert "PRIMARY KEY (conversation_id, table_key)" in preparation_ddl
    assert "prepared_table" in _CHAT_TABLES
    # The questions each API key was answered (engine/api_usage.py): one row a key and month, the serving role's to
    # write, tied to no conversation, so the count outlives the key's lapsed chats.
    usage = CHAT_MIGRATIONS[12]
    assert usage.name == "api_usage"
    usage_ddl = "\n".join(usage.statements)
    assert '"chat"."api_usage"' in usage_ddl and "PRIMARY KEY (principal, month)" in usage_ddl
    assert "REFERENCES" not in usage_ddl and "api_usage" in _CHAT_TABLES
    # Each settled turn of a chat (engine/conversations.py TurnStore): kept by its key, in the order the turns
    # settled, gone with its conversation, and the serving role's to write.
    turns = CHAT_MIGRATIONS[13]
    assert turns.name == "conversation_turn"
    turn_ddl = "\n".join(turns.statements)
    assert '"chat"."conversation_turn"' in turn_ddl and "ON DELETE CASCADE" in turn_ddl
    assert "PRIMARY KEY (conversation_id, turn_key)" in turn_ddl and "UNIQUE (conversation_id, seq)" in turn_ddl
    assert "conversation_turn" in _CHAT_TABLES
    # The version of the sheets each kept answer read (engine/conversations.py _answer_stale): added beside the turn,
    # nullable (turns kept before it say nothing), with no default and no rewrite of the table.
    version = CHAT_MIGRATIONS[14]
    assert version.name == "turn_dataset_version"
    version_ddl = "\n".join(version.statements)
    assert 'ALTER TABLE "chat"."conversation_turn" ADD COLUMN IF NOT EXISTS dataset_version integer' in version_ddl
    assert "NOT NULL" not in version_ddl and "DEFAULT" not in version_ddl and "dataset_version > 0" in version_ddl
    # Each kept turn's engine calls, which its read-as line is drawn from (engine/conversations.py TurnStore): nullable, and
    # an answer kept before it takes its line from the workbook it saved.
    calls = CHAT_MIGRATIONS[15]
    assert calls.name == "turn_calls"
    column, filled = calls.statements
    assert column == 'ALTER TABLE "chat"."conversation_turn" ADD COLUMN IF NOT EXISTS calls jsonb'
    assert "SET calls = held.calls" in filled and "WHERE t.calls IS NULL" in filled and "response->>'read_as' <> ''" in filled


def test_knowledgebase_migration_installs_definer_functions():
    assert [migration.version for migration in KNOWLEDGEBASE_MIGRATIONS] == [1, 2, 3, 4]
    assert KNOWLEDGEBASE_MIGRATIONS[0].name == "lazy_fill_definer_functions"
    statements = KNOWLEDGEBASE_MIGRATIONS[0].statements
    definers = [s for s in statements if "SECURITY DEFINER" in s]
    assert len(definers) == 3
    # Every definer pins search_path so the dynamic SQL cannot be captured.
    assert all("SET search_path = pg_catalog, pg_temp" in s for s in definers)
    # Default PUBLIC EXECUTE must be revoked on every function.
    revokes = [s for s in statements if s.startswith("REVOKE ALL ON FUNCTION")]
    assert len(revokes) == 3
    # The entity upsert keeps the qid arbiter — the structural guard that limits it
    # to entity-shaped (qid PRIMARY KEY) lazy tables.
    assert any("ON CONFLICT (qid) DO NOTHING" in s for s in definers)
    connection = _Connection()
    # definer functions, then the schedule table, then the words(type, norm) resolution index
    assert migrate_knowledgebase(connection) == (1, 2, 3, 4)
    assert migrate_knowledgebase(connection) == ()
    # Separate ledgers: the chat and knowledgebase entries must not collide on version numbers.
    assert migrate_chat(connection) == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)


def test_serving_path_has_no_direct_knowledgebase_writes():
    """Shared facts are synchronized offline; requests neither fetch nor write them."""
    assert not pathlib.Path("engine/knowledge_sync.py").exists()
    for relative in ("engine/entities.py", "engine/knowledge_query.py"):
        source = pathlib.Path(relative).read_text(encoding="utf-8")
        assert "engine.knowledge_sync" not in source
        assert "urllib.request" not in source


class _GrantCursor:
    def __init__(self, functions_exist=True, schedule_exists=True):
        self.functions_exist = functions_exist
        self.schedule_exists = schedule_exists
        self.one = None
        self.grants = []

    def execute(self, statement, params=None):
        text = str(statement)
        if "to_regprocedure" in text:
            self.one = (params[0] if self.functions_exist else None,)
        elif "REVOKE EXECUTE ON FUNCTION" in text:
            self.grants.append(text)
        elif "has_function_privilege" in text:
            self.one = (False,)
        elif "has_schema_privilege" in text:
            self.one = (False, False)           # no CREATE, no direct DML
        elif "to_regclass" in text:
            self.one = ("knowledgebase.schedule" if self.schedule_exists else None,)
        elif "GRANT SELECT ON TABLE" in text:
            self.grants.append(text)
        elif "has_table_privilege" in text and "schedule" in text:
            self.one = (True, False)            # SELECT yes, writes no

    def fetchone(self):
        return self.one


def test_shared_read_boundary_revokes_legacy_write_functions():
    cur = _GrantCursor(functions_exist=False)
    apply_shared_read_boundary(cur, "serving")
    cur = _GrantCursor()
    apply_shared_read_boundary(cur, "serving")
    revokes = [statement for statement in cur.grants if "REVOKE EXECUTE" in statement]
    assert len(revokes) == len(_LEGACY_LAZY_FILL_FUNCTIONS) == 3
    # The serving freshness guard READS the catalog, so the bootstrap must grant it — SELECT only.
    assert any("GRANT SELECT ON TABLE" in g and "schedule" in g for g in cur.grants)
    missing = _GrantCursor(schedule_exists=False)
    try:
        apply_shared_read_boundary(missing, "serving")
        raise AssertionError("a missing schedule table must fail the bootstrap")
    except RuntimeError as exc:
        assert "app_migrations" in str(exc)


def test_serving_role_has_no_cluster_level_capabilities():
    class Cursor:
        def __init__(self, before=(False, True, True, True, True), after=(False,) * 5,
                     cloudsql_role=True, remains_member=False):
            self.rows = [before, (cloudsql_role,), after]
            if cloudsql_role:
                self.rows.append((remains_member,))
            self.statements = []

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))

        def fetchone(self):
            return self.rows.pop(0)

    cur = Cursor()
    harden_runtime_role(cur, "serving")
    statements = "\n".join(statement for statement, _ in cur.statements)
    for attribute in ("NOCREATEDB", "NOCREATEROLE", "NOREPLICATION", "NOBYPASSRLS"):
        assert attribute in statements
    assert "REVOKE cloudsqlsuperuser" in statements

    ordinary = Cursor(cloudsql_role=False)
    harden_runtime_role(ordinary, "serving")
    assert "REVOKE cloudsqlsuperuser" not in "\n".join(
        statement for statement, _ in ordinary.statements
    )

    try:
        harden_runtime_role(Cursor(before=(True, False, False, False, False)), "serving")
        raise AssertionError("a superuser serving role was accepted")
    except ValueError:
        pass

    try:
        harden_runtime_role(Cursor(after=(False, False, True, False, False)), "serving")
        raise AssertionError("an incompletely hardened serving role was accepted")
    except RuntimeError:
        pass

    try:
        harden_runtime_role(Cursor(remains_member=True), "serving")
        raise AssertionError("cloudsqlsuperuser membership survived the hardening audit")
    except RuntimeError:
        pass


def test_request_path_contains_no_shared_chat_ddl():
    assert not hasattr(conversations, "_CHAT_DDL")
    assert not hasattr(conversations, "_ensure")


def test_expired_conversation_cleanup_is_bounded_and_identifier_guarded():
    from unittest.mock import patch

    valid = "c_" + "a" * 32

    class Cursor:
        def __init__(self):
            self.statements = []

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))

        def fetchall(self):
            return [(valid,), ("knowledgebase",)]

    class Connection:
        def __init__(self):
            self.cur, self.commits, self.rollbacks, self.closed = Cursor(), 0, 0, False

        def cursor(self): return self.cur
        def commit(self): self.commits += 1
        def rollback(self): self.rollbacks += 1
        def close(self): self.closed = True

    connection = Connection()
    with patch.object(conversations, "_pg", return_value=connection):
        assert conversations.cleanup_expired_conversations(limit=10) == 1
    sql = "\n".join(statement for statement, _ in connection.cur.statements)
    assert f'DROP SCHEMA IF EXISTS "{valid}" CASCADE' in sql
    assert 'DROP SCHEMA IF EXISTS "knowledgebase"' not in sql
    assert connection.commits == 1 and connection.rollbacks == 0 and connection.closed


def test_retention_job_bypasses_model_artifact_gate():
    dockerfile = pathlib.Path("Dockerfile").read_text(encoding="utf-8")
    assert '"engine.retention_cleanup"' in dockerfile
    assert '"engine.trace_cleanup"' not in dockerfile


def test_schedule_catalog_is_honest_about_what_it_claims():
    """The catalog must describe the tables the world path ACTUALLY joins, and must not silently
    imply an automatic cadence for manually rebuilt projections."""
    from db.sync.schedule import CATALOG
    names = {m.table_name for m in CATALOG}
    # The tables engine/data/word_*.json routes a filter to must all be declared, or the guard
    # reports "no maintenance record" on ordinary geo questions.
    for routed in ("city", "country", "u_s_state", "exchange_rate"):
        assert routed in names, f"{routed} is joined by the world path but undeclared"
    # The "... in the World" relations are VIEWS over the base tables (db/init.sql); scheduling
    # them would double-count the same data under two names.
    assert not any(n.endswith("in the World") for n in names), "views must not be scheduled"
    by_name = {m.table_name: m for m in CATALOG}
    assert by_name["exchange_rate"].cadence_hours == 24, "the ECB job runs daily"
    assert by_name["exchange_rate"].source_schema == "ecb", "must point at the release table"
    for projection in ("city", "country"):
        assert by_name[projection].cadence_hours is None
        assert "build_qid_world.py" in by_name[projection].note
    assert all(m.cadence_hours is None or m.cadence_hours > 0 for m in CATALOG)


def test_schedule_migration_and_base_schema_agree():
    """A fresh database (init.sql) and a migrated one must end up with the SAME table, or the two
    deployment paths quietly diverge."""
    import pathlib

    from db.sync.app_migrations import KNOWLEDGEBASE_MIGRATIONS
    v2 = [m for m in KNOWLEDGEBASE_MIGRATIONS if m.version == 2]
    assert v2 and v2[0].name == "maintenance_schedule", "the schedule migration must be v2"
    ddl = v2[0].statements[0]
    init = pathlib.Path("db/init.sql").read_text(encoding="utf-8")
    assert 'CREATE TABLE IF NOT EXISTS knowledgebase."schedule"' in init, "init.sql must declare it"
    for column in ("table_name", "source", "cadence_hours", "last_refreshed_at",
                   "last_release_id", "row_count"):
        assert column in ddl and column in init, f"{column} must exist on both paths"
    assert "schedule_cadence_positive" in ddl and "schedule_cadence_positive" in init


def test_words_index_migration_and_base_schema_agree():
    """Regression for OBSERVED drift: db/init.sql declared a words norm index, deployed production
    did not have one, and nothing reconciled them — so every resolution lookup sequentially scanned
    the 790 MB words heap. A fresh database gets the index from init.sql and an existing one gets it
    from v3; this test fails if either declaration is dropped or the two stop matching. The index is
    norm-LEADING: the serving shapes constrain type positively, negatively, or not at all, and on
    PostgreSQL 16 only a norm-leading index can seek for all of them."""
    import pathlib

    from db.sync.app_migrations import KNOWLEDGEBASE_MIGRATIONS
    v3 = [m for m in KNOWLEDGEBASE_MIGRATIONS if m.version == 3]
    assert v3 and v3[0].name == "words_norm_type_index", "the words index migration must be v3"
    ddl = v3[0].statements[0]
    init = pathlib.Path("db/init.sql").read_text(encoding="utf-8")
    for declaration in (ddl, init):
        assert "ix_words_norm_type" in declaration, "both paths must declare the index by name"
        assert 'knowledgebase."words"(norm, type)' in declaration, (
            "both paths must build the SAME (norm, type) index — a different column order is a "
            "different index and would not serve the same lookups")
    assert 'knowledgebase."words"(type, norm)' not in init, (
        "the superseded type-leading DDL must not linger in init.sql")
    assert "IF NOT EXISTS" in ddl, "the migration must be idempotent (v3 may re-run on a fresh db)"
    assert "CONCURRENTLY" not in ddl, (
        "migrations run in one transaction, where PostgreSQL forbids CREATE INDEX CONCURRENTLY")


def test_the_qid_label_lookup_has_a_qid_leading_index_on_both_paths():
    """2026-10-27: the qid -> canonical label lookup filters on qid alone, and the only index holding qid led with
    type, so every label lookup walked the whole index (431 ms for 12 qids; up to 6.1 s in production)."""
    import pathlib

    from db.sync.app_migrations import KNOWLEDGEBASE_MIGRATIONS
    v4 = [m for m in KNOWLEDGEBASE_MIGRATIONS if m.version == 4]
    assert v4 and v4[0].name == "words_qid_index", "the qid index migration must be v4"
    ddl = v4[0].statements[0]
    init = pathlib.Path("db/init.sql").read_text(encoding="utf-8")
    for declaration in (ddl, init):
        assert 'ix_words_qid ' in declaration and 'knowledgebase."words"(qid)' in declaration, declaration[:200]
    assert "IF NOT EXISTS" in ddl and "CONCURRENTLY" not in ddl
    prepared = pathlib.Path("engine/prepared.py").read_text(encoding="utf-8")
    assert "WHERE qid = ANY(%s) AND canonical IS NOT NULL" in prepared, (
        "the lookup this index serves changed: check the index still leads with what it filters on")


def test_legacy_tenant_schemas_are_adopted_by_the_serving_role():
    """Regression for an OBSERVED production 500 (2026-09-07): after the serving role migration,
    per-tenant schemas still owned by the admin role denied CREATE, so reference-data saves failed
    with InsufficientPrivilege and older conversations could not be re-served (78 conversations,
    6 users, all 10 reference schemas). Fresh-conversation testing could never see it."""
    from db.reference_grants import adopt_legacy_tenant_schemas

    class Cursor:
        def __init__(self):
            self.statements = []
            self.rows = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append(text)
            if "FROM pg_namespace" in text and "nspowner" in text:
                self.rows = [("c_" + "a" * 32,), ("m_" + "b" * 32,)]
            elif "FROM pg_tables" in text:
                self.rows = [("orders",)]
            elif "current_user" in text and "pg_has_role" in text:
                self.rows = [("postgres", False)]        # admin must take membership to reassign
            elif "count(*)" in text and "has_schema_privilege" in text:
                self.rows = [(0,)]                       # audit: nothing left unwritable

        def fetchall(self):
            return list(self.rows)

        def fetchone(self):
            return self.rows[0]

    cur = Cursor()
    adopted = adopt_legacy_tenant_schemas(cur, "serving")
    assert adopted == {"conversation": 1, "reference": 1, "tables": 2}
    joined = chr(10).join(cur.statements)
    # psycopg2 composes identifiers, so assert on the composed parts rather than raw SQL text.
    assert "ALTER SCHEMA " in joined and "ALTER TABLE " in joined
    assert "Identifier('c_" in joined and "Identifier('m_" in joined
    assert "Identifier('orders')" in joined and "Identifier('serving')" in joined
    # The admin takes role membership only to reassign, and hands it straight back.
    assert "GRANT " in joined and "REVOKE " in joined
    assert joined.index("GRANT ") < joined.index("ALTER SCHEMA ") < joined.index("REVOKE ")
    # Shared schemas must NEVER change hands — serving reads them without owning them.
    for shared in ("knowledgebase", "chat", "public"):
        assert f"Identifier('{shared}')" not in joined

    class FailingAudit(Cursor):
        def execute(self, statement, params=None):
            super().execute(statement, params)
            if "count(*)" in str(statement) and "has_schema_privilege" in str(statement):
                self.rows = [(3,)]                       # three schemas still deny CREATE
    try:
        adopt_legacy_tenant_schemas(FailingAudit(), "serving")
        raise AssertionError("an incomplete adoption must fail loudly, not report success")
    except RuntimeError as exc:
        assert "still deny CREATE" in str(exc)


def test_serving_guard_consults_the_catalog_instead_of_skipping():
    """Regression for the observed gap: a world table with no per-row updated_at produced NO
    freshness signal at all — the guard simply did not run. An answer converted at the knowledgebase's exchange rates
    reads the maintenance catalog (engine/knowledge_query.py KnowledgeQuery.serve)."""
    import pathlib
    kq = pathlib.Path("engine/knowledge_query.py").read_text(encoding="utf-8")
    assert '_table_freshness(database.connection, "exchange_rate", as_of)' in kq, \
        "a converted answer must consult the catalog"
    kt = pathlib.Path("engine/knowledge_tables.py").read_text(encoding="utf-8")
    freshness = kt[kt.index("def _table_freshness"):kt.index("def _days")]
    # The guard runs inside serve(), where an exception costs the user their answer, so the
    # catalog read must tolerate a database that predates the migration WITHOUT raising.
    assert 'has_table("schedule", "knowledgebase")' in freshness, "must probe before selecting"
    # It must also read through the request's database the query already holds (engine/prepared.py), which
    # holds the catalog. Opening a connection here turned a transient network blip into a lost answer
    # ("total amount in France" -> None) when this was first written.
    assert "def _table_freshness(self, con, table, as_of)" in kt, "must read via the live connection"
    assert "_pg()" not in freshness, "the freshness read must not open its own connection"


def test_durable_retry_relation_has_explicit_serving_grants():
    assert "request_job" in _CHAT_TABLES
    assert any(m.name == "durable_request_replay" for m in CHAT_MIGRATIONS)


def test_the_engine_refuses_a_database_missing_a_migration_it_needs():
    """Production served code needing chat migration 11 on a database at 10, and every chat question
    failed on the missing chat.request_job for ten hours (2026-10-04). The engine compares the
    ledger with the code before it accepts traffic, and drift counts as missing."""
    from db.sync.app_migrations import KNOWLEDGEBASE_MIGRATIONS, pending_migrations

    class Cursor:
        def __init__(self, ledgers):
            self.ledgers, self.rows = ledgers, None

        def execute(self, statement, params=None):
            if statement.startswith("SELECT to_regclass"):
                schema = params[0].split(".")[0]
                self.rows = [(params[0] if schema in self.ledgers else None,)]
            else:
                schema = re.search(r'FROM "(\w+)"', statement).group(1)
                self.rows = list(self.ledgers[schema])

        def fetchone(self):
            return self.rows[0]

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    class Connection:
        def __init__(self, ledgers):
            self.ledgers = ledgers

        def cursor(self):
            return Cursor(self.ledgers)

    def ledger(migrations):
        return [(m.version, m.name, m.checksum) for m in migrations]

    current = {"chat": ledger(CHAT_MIGRATIONS), "knowledgebase": ledger(KNOWLEDGEBASE_MIGRATIONS)}
    assert pending_migrations(Connection(current)) == []
    at_ten = dict(current, chat=[row for row in current["chat"] if row[0] <= 10])
    assert pending_migrations(Connection(at_ten)) == ["chat v11:durable_request_replay", "chat v12:prepared_tables",
                                                      "chat v13:api_usage", "chat v14:conversation_turn",
                                                      "chat v15:turn_dataset_version", "chat v16:turn_calls"]
    drifted = dict(current, chat=[(v, n, "0" * 64 if v == 11 else c) for v, n, c in current["chat"]])
    assert pending_migrations(Connection(drifted)) == ["chat v11:durable_request_replay"]
    no_ledger = {"knowledgebase": current["knowledgebase"]}
    assert len(pending_migrations(Connection(no_ledger))) == len(CHAT_MIGRATIONS)

    from unittest.mock import patch

    from engine import server
    with patch("db.sync.app_migrations.pending_migrations", return_value=["chat v11:durable_request_replay"]), \
            patch("engine.pg._pg", return_value=type("C", (), {"close": lambda self: None})()):
        try:
            server.require_current_schema()
            raise AssertionError("the engine started on a database missing a migration")
        except RuntimeError as exc:
            assert "migrations pending" in str(exc)
    # The serving role can read the ledgers, and the deployment turns the check on explicitly.
    grants = pathlib.Path("db/reference_grants.py").read_text(encoding="utf-8")
    assert 'sql.Identifier("schema_migration")' in grants
    infra = pathlib.Path("infra/main.tf").read_text(encoding="utf-8")
    assert 'name  = "REQUIRE_CURRENT_SCHEMA"' in infra and "var.require_current_schema" in infra


TESTS = [
    test_durable_retry_relation_has_explicit_serving_grants,
    test_the_engine_refuses_a_database_missing_a_migration_it_needs,
    test_chat_migration_is_admin_run_and_idempotent,
    test_knowledgebase_migration_installs_definer_functions,
    test_serving_path_has_no_direct_knowledgebase_writes,
    test_shared_read_boundary_revokes_legacy_write_functions,
    test_serving_role_has_no_cluster_level_capabilities,
    test_legacy_tenant_schemas_are_adopted_by_the_serving_role,
    test_schedule_catalog_is_honest_about_what_it_claims,
    test_schedule_migration_and_base_schema_agree,
    test_words_index_migration_and_base_schema_agree,
    test_the_qid_label_lookup_has_a_qid_leading_index_on_both_paths,
    test_serving_guard_consults_the_catalog_instead_of_skipping,
    test_request_path_contains_no_shared_chat_ddl,
    test_expired_conversation_cleanup_is_bounded_and_identifier_guarded,
    test_retention_job_bypasses_model_artifact_gate,
]


def main():
    failed = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\napp migrations: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
