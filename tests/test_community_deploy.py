"""Hermetic contracts for the public guided GCP deployment."""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from db.sync import community_bootstrap as bootstrap_module
from db.sync import schedule as schedule_module

ROOT = Path(__file__).resolve().parents[1]


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_bootstrap_plan_is_minimal_deterministic_and_non_shell():
    plan = bootstrap_module.command_plan()
    assert plan == bootstrap_module.command_plan(), "the build plan must be deterministic"
    # Every step is an argv tuple invoking a module directly — never a shell string, so no
    # deployment input can be word-split or expanded into the bootstrap.
    for command in plan:
        assert isinstance(command, tuple) and all(isinstance(part, str) for part in command)
        assert command[:2] == (sys.executable, "-m"), command
    assert (sys.executable, "-m", "db.sync.sync_wikidata", "--reset", "--high-only") in plan, \
        "the community seed must stay the bounded --high-only import, not the multi-hour full sync"
    assert (sys.executable, "-m", "db.sync.build_qid_world") in plan, \
        "QID serving projections must be built before requests, never lazily"
    assert (sys.executable, "-m", "db.sync.sources.iana.sync") in plan


def test_qid_world_projection_is_an_offline_atomic_transform():
    from db.sync.build_qid_world import rebuild

    class Cursor:
        def __init__(self):
            self.statements = []
            self.rowcount = 0
            self.one = (0,)

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if 'INSERT INTO knowledgebase."country"' in text and "SELECT qid" in text:
                self.rowcount = 196
            elif 'INSERT INTO knowledgebase."city"' in text and "SELECT qid" in text:
                self.rowcount = 1234
            elif text.startswith('SELECT count(*) FROM knowledgebase."'):
                self.one = (1234 if '"city"' in text else 196,)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return []

        def close(self):
            return None

    class Connection:
        def __init__(self):
            self.cursor_value = Cursor()
            self.commits = 0
            self.rollbacks = 0

        def cursor(self):
            return self.cursor_value

        def commit(self):
            self.commits += 1

        def rollback(self):
            self.rollbacks += 1

    connection = Connection()
    assert rebuild(connection) == {"city": 1234, "country": 196}
    sql = "\n".join(statement for statement, _ in connection.cursor_value.statements)
    assert "FROM public.settlement" in sql and "FROM public.country" in sql
    assert 'TRUNCATE knowledgebase."city", knowledgebase."country"' in sql
    # Name lookups are indexed: a missing index made each served place lookup a ~150 ms scan (2026-09-30).
    assert 'ON knowledgebase."city" (lower(name))' in sql and 'ON knowledgebase."country" (lower(name))' in sql
    assert connection.commits == 1 and connection.rollbacks == 0
    source = _text("db/sync/build_qid_world.py")
    assert "urllib" not in source and "requests" not in source


def test_qid_world_rebuild_converges_a_legacy_text_column_to_its_declared_type():
    # knowledgebase."city" was pre-created with all-TEXT property columns, and the rebuild only added missing
    # columns, so population stayed text: the served "What is the total population?" summed the text into
    # 1426479827518622326844519127886040 and, once text sums were refused, was declined (2026-09-28).
    from db.sync.build_qid_world import rebuild

    live = {
        "city": [("qid", "text"), ("name", "text"), ("country", "text"), ("population", "text"),
                 ("updated_at", "date"), ("source", "text"), ("described_by_source", "text")],
        "country": [("qid", "text"), ("name", "text"), ("continent", "text"), ("currency", "text"),
                    ("capital", "text"), ("population", "bigint"), ("updated_at", "date")],
    }

    class Cursor:
        rowcount = 1

        def __init__(self):
            self.statements = []
            self.rows = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append(text)
            self.rows = live[params[0]] if "information_schema.columns" in text else []

        def fetchall(self):
            return list(self.rows)

        def fetchone(self):
            return (0,)

        def close(self):
            return None

    class Connection:
        def __init__(self):
            self.cursor_value = Cursor()

        def cursor(self):
            return self.cursor_value

        def commit(self):
            return None

        def rollback(self):
            raise AssertionError("the rebuild rolled back")

    connection = Connection()
    rebuild(connection)
    statements = connection.cursor_value.statements
    changed = [s for s in statements if s.startswith('ALTER TABLE knowledgebase."') and " ADD COLUMN " not in s]
    assert changed == [
        'ALTER TABLE knowledgebase."city" ALTER COLUMN "population" TYPE bigint USING "population"::bigint'
    ], changed
    # Contrast: a column already of its declared type is left alone ("country".population), and so is an extra
    # legacy column; a declared column the table lacks is added.
    assert 'ALTER TABLE knowledgebase."country" ADD COLUMN "source" text' in statements
    assert not any('"described_by_source"' in s for s in statements)
    # The type changes on the emptied table, before any row is inserted, so no value is converted.
    truncate = next(i for i, s in enumerate(statements) if s.startswith("TRUNCATE"))
    insert = next(i for i, s in enumerate(statements) if 'INSERT INTO knowledgebase."city"' in s)
    assert truncate < statements.index(changed[0]) < insert


class _Recorded:
    """A connection and cursor that record each statement and commit, in order, for the lock tests below."""

    def __init__(self, column: bool, rows: dict[str, list] | None = None, events: list | None = None):
        self.events, self.column, self.rows, self.result = [] if events is None else events, column, rows or {}, []
        self.rowcount = 0

    def cursor(self):
        return self

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.events.append(text)
        self.result = next((rows for start, rows in self.rows.items() if text.startswith(start)), [])
        if "pg_attribute" in text:
            self.result = [(1,)] if self.column else ([(0,)] if "count(*)" in text else [])

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchall(self):
        return list(self.result)

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("close")


def test_the_region_fill_holds_no_lock_on_settlement_while_it_reads_wikidata():
    # sync_regions ran ALTER TABLE settlement ADD COLUMN IF NOT EXISTS (an exclusive lock, even when the column
    # exists) and kept its transaction open across 45 minutes of Wikidata reads: served "near Paris" lookups of
    # public.settlement waited on the lock for 35 minutes until the fill was stopped (2026-12-01).
    import psycopg2.extras
    from db.sync import sync_wikidata

    # Then, the connection held idle through those reads was dropped by the server, and the 45 minutes of reads were
    # lost at the write (2026-12-01): no connection is held across the reads; the write opens its own.
    for column in (True, False):
        events = []
        rows = {"SELECT qid FROM admin": [("Q1",)], "SELECT DISTINCT admin_qid FROM settlement": [("Q1",), ("Q2",)],
                "SELECT count(*), count(region_qid)": [(10, 1)]}
        saved = (sync_wikidata.connect, sync_wikidata.wdqs, sync_wikidata.time.sleep,
                 psycopg2.extras.execute_values)
        sync_wikidata.connect = lambda: events.append("connect") or _Recorded(column, rows, events)
        sync_wikidata.wdqs = lambda query: events.append("read") or []
        sync_wikidata.time.sleep = lambda seconds: None
        psycopg2.extras.execute_values = lambda cur, sql, rows, page_size=100: cur.execute(sql)
        try:
            sync_wikidata.sync_regions()
        finally:
            (sync_wikidata.connect, sync_wikidata.wdqs, sync_wikidata.time.sleep,
             psycopg2.extras.execute_values) = saved
        first_read, last_read = events.index("read"), len(events) - 1 - events[::-1].index("read")
        assert events[first_read - 2:first_read] == ["commit", "close"], events
        assert events.count("connect") == 2 and events.index("connect", first_read) > last_read, events
        assert events[-1] == "close" and "UPDATE" in " ".join(events[last_read:]), events
        alters = [event for event in events if event.startswith("ALTER")]
        assert alters == ([] if column else ["ALTER TABLE settlement ADD COLUMN region_qid text"]), alters
        # The ALTER commits on its own: its lock is not held while the settlement rows are read either.
        assert all(events[events.index(alter) + 1] == "commit" for alter in alters), events
        assert not column or not any("lock_timeout" in event for event in events)


def test_the_city_rebuild_never_alters_the_settlement_staging_table():
    # The rebuild's ALTER TABLE public.settlement ADD COLUMN IF NOT EXISTS held settlement's exclusive lock for
    # the rebuild's whole transaction, blocking served "near <city>" reads (2026-12-01). It reads the region
    # column when the sync has made it and projects no region when not.
    from db.sync.build_qid_world import rebuild

    for column in (True, False):
        connection = _Recorded(column, {"SELECT count(*) FROM knowledgebase.": [(1,)]})
        rebuild(connection)
        statements = [event for event in connection.events if event not in ("commit", "rollback", "close")]
        assert not any(statement.startswith("ALTER") and "settlement" in statement for statement in statements)
        insert = next(s for s in statements if s.startswith('INSERT INTO knowledgebase."city"'))
        assert ("region_qid, CURRENT_DATE" in insert) is column, insert
        assert connection.events.count("commit") == 1


def test_state_projection_builder_does_not_pull_the_model_runtime():
    """The state projection builder must stay importable in the minimal sync image."""
    source = _text("db/sync/build_u_s_state.py")
    assert "from engine.embeddings" not in source
    assert "import torch" not in source
    assert "from engine" not in source
    from db.sync.build_u_s_state import normalize_surface
    from db.sync._normalize import normalize_surface as shared_normalize_surface

    assert normalize_surface is shared_normalize_surface
    assert normalize_surface("The U.S.") == "us"
    assert normalize_surface("New York") == "newyork"


def test_state_projection_rebuild_is_atomic_and_reports_unresolved_rows():
    from db.sync.build_u_s_state import rebuild

    class Cursor:
        def __init__(self):
            self.rowcount = 1
            self.rows = []
            self.statements = []

        def execute(self, statement, params=None):
            text = str(statement)
            self.statements.append((text, params))
            if "type='state'" in text:
                self.rows = [("newyork", "Q1384")]
            elif "type='country'" in text:
                self.rows = [("unitedstates", "Q30")]
            elif 'FROM knowledgebase."country"' in text:
                self.rows = [("Q30", "Q49")]
            elif 'FROM knowledgebase."States"' in text:
                self.rows = [("New York", "United States"), ("Unknown", "United States")]
            elif 'SELECT count(*) FROM knowledgebase."u_s_state"' in text:
                self.rows = [(1,)]
            else:
                self.rows = []

        def fetchall(self):
            return list(self.rows)

        def fetchone(self):
            return self.rows[0]

        def close(self):
            pass

    class Connection:
        def __init__(self):
            self.cursor_value = Cursor()
            self.commits = 0
            self.rollbacks = 0

        def cursor(self):
            return self.cursor_value

        def commit(self):
            self.commits += 1

        def rollback(self):
            self.rollbacks += 1

        def close(self):
            pass

    connection = Connection()
    assert rebuild(connection) == {"inserted": 1, "skipped": 1, "total": 1}
    sql = "\n".join(statement for statement, _ in connection.cursor_value.statements)
    assert 'TRUNCATE knowledgebase."u_s_state"' in sql
    assert connection.commits == 1 and connection.rollbacks == 0


def test_bootstrap_builds_every_table_the_maintenance_catalog_promises():
    """A deployment must not advertise upkeep for a table it never built.

    `knowledgebase.schedule` is seeded from `db/sync/schedule.py:CATALOG`, and each offline-maintained
    entry names the `db/sync/<module>.py` that produces it. Those builders must all run in the
    bootstrap, or the catalog claims a table the community database does not have.
    """
    modules = {step[2] for step in bootstrap_module.command_plan()}
    missing = {}
    for entry in schedule_module.CATALOG:
        for builder in re.findall(r"db/sync/([a-z0-9_]+)\.py", entry.note):
            if f"db.sync.{builder}" not in modules:
                missing[entry.table_name] = builder
    assert not missing, f"catalog tables whose builder the bootstrap never runs: {missing}"


def test_bootstrap_replays_and_abstains_after_ready_version():
    class Cursor:
        def __init__(self, statements):
            self.statements = statements

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params))

    class Connection:
        def __init__(self):
            self.statements = []
            self.commits = 0

        def cursor(self):
            return Cursor(self.statements)

        def commit(self):
            self.commits += 1

        def rollback(self):
            self.statements.append(("ROLLBACK", None))

    originals = (
        bootstrap_module._initialize_database,
        bootstrap_module._ready,
        bootstrap_module._mark,
        bootstrap_module._grant_serving_access,
    )
    events = []
    ready = False
    try:
        bootstrap_module._initialize_database = lambda connection: events.append("initialize")
        bootstrap_module._ready = lambda connection: ready
        bootstrap_module._mark = lambda connection, status, error=None: events.append(
            (status, error)
        )
        bootstrap_module._grant_serving_access = (
            lambda connection, role, datasets: events.append((role, datasets))
        )
        connection = Connection()
        ran = []
        assert bootstrap_module.bootstrap(
            connection, "serving", runner=lambda command: ran.append(tuple(command))
        )
        assert tuple(ran) == bootstrap_module.command_plan()
        assert ("running", None) in events and ("ready", None) in events
        assert ("serving", frozenset({"iana_country"})) in events

        ready = True
        events.clear()
        ran.clear()
        assert not bootstrap_module.bootstrap(
            connection, "serving", runner=lambda command: ran.append(tuple(command))
        )
        assert ran == []
        assert events == ["initialize"]
        assert any("pg_advisory_lock" in statement for statement, _ in connection.statements)
        assert any("pg_advisory_unlock" in statement for statement, _ in connection.statements)
    finally:
        (
            bootstrap_module._initialize_database,
            bootstrap_module._ready,
            bootstrap_module._mark,
            bootstrap_module._grant_serving_access,
        ) = originals


def test_bootstrap_records_failure_and_rejects_privileged_serving_role():
    original_initialize = bootstrap_module._initialize_database
    original_ready = bootstrap_module._ready
    original_mark = bootstrap_module._mark
    try:
        bootstrap_module._initialize_database = lambda connection: None
        bootstrap_module._ready = lambda connection: False
        marks = []
        bootstrap_module._mark = lambda connection, status, error=None: marks.append((status, error))

        class Connection:
            class Cursor:
                def __enter__(self): return self
                def __exit__(self, *_): return False
                def execute(self, *_): return None

            def cursor(self): return self.Cursor()
            def commit(self): return None
            def rollback(self): return None

        connection = Connection()
        try:
            bootstrap_module.bootstrap(
                connection,
                "serving",
                runner=lambda command: (_ for _ in ()).throw(RuntimeError("source unavailable")),
            )
        except RuntimeError as exc:
            assert str(exc) == "source unavailable"
        else:
            raise AssertionError("failed bootstrap was accepted")
        assert marks == [("running", None), ("failed", "source unavailable")]

        try:
            bootstrap_module.bootstrap(connection, "postgres")
        except ValueError:
            pass
        else:
            raise AssertionError("postgres was accepted as the serving role")
    finally:
        bootstrap_module._initialize_database = original_initialize
        bootstrap_module._ready = original_ready
        bootstrap_module._mark = original_mark


def test_seed_import_rebuilds_typed_qid_projections_before_granting_access():
    from db.sync import community_seed_import as seed_import

    events = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, statement, params=None):
            events.append(("sql", str(statement)))

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            events.append(("commit", None))

        def rollback(self):
            events.append(("rollback", None))

    with tempfile.TemporaryDirectory() as tmp:
        seed_path = Path(tmp) / "community.dump"
        seed_path.write_bytes(b"fixture")
        patches = {
            (seed_import, "_initialize_database"): lambda connection: None,
            (seed_import, "_ready"): lambda connection: False,
            (seed_import, "_mark"): lambda connection, status, error=None: events.append(("mark", status)),
            (seed_import, "_download"): lambda *args: str(seed_path),
            (seed_import, "_restore"): lambda path: events.append(("restore", path)),
            (seed_import.subprocess, "run"): lambda command, check: events.append(("run", tuple(command))),
            (seed_import, "_grant_serving_access"): lambda *args: events.append(("grant", None)),
        }
        originals = {key: getattr(*key) for key in patches}
        try:
            for (owner, name), value in patches.items():
                setattr(owner, name, value)
            assert seed_import.import_seed(
                Connection(), "serving", frozenset(), "https://example.invalid/seed.dump", "a" * 64,
            )
        finally:
            for (owner, name), value in originals.items():
                setattr(owner, name, value)
    commands = [event[1] for event in events if event[0] == "run"]
    assert commands == [
        (sys.executable, "-m", "db.sync.app_migrations"),
        (sys.executable, "-m", "db.sync.build_qid_world"),
    ]
    assert events.index(("grant", None)) > events.index(("run", commands[-1]))

    # An upgrade finds the seed ready and still applies this image's migrations and grants: returning
    # early served new code on the old schema (2026-10-04).
    events.clear()
    patches[(seed_import, "_ready")] = lambda connection: True
    originals = {key: getattr(*key) for key in patches}
    try:
        for (owner, name), value in patches.items():
            setattr(owner, name, value)
        assert seed_import.import_seed(
            Connection(), "serving", frozenset(), "https://example.invalid/seed.dump", "a" * 64,
        ) is False
    finally:
        for (owner, name), value in originals.items():
            setattr(owner, name, value)
    assert [event for event in events if event[0] in ("run", "grant", "restore")] == [
        ("run", (sys.executable, "-m", "db.sync.app_migrations")), ("grant", None)]


def test_public_deployer_has_isolated_state_and_cost_safe_defaults():
    versions = _text("infra/versions.tf")
    assert 'backend "gcs" {}' in versions
    assert "prereasoner-inference-tfstate" not in versions

    deploy = _text("deploy/gcp/deploy.sh")
    for required in (
        "-backend-config=\"bucket=${STATE_BUCKET}\"",
        "-backend-config=\"prefix=${STATE_PREFIX}\"",
        "-var=db_availability_type=ZONAL",
        "-var=min_instances=0",
        "-var=gemini_model=gemini-3.8-flash",
        "community-seed-v4.dump",
        "db.sync.community_seed_import",
        "-var=enrichment_active_datasets=iana_country",
        "image_summary.digest",
        "@${digest}",
        "terraform -chdir=\"$ROOT/infra\" plan",
        "Temporary Prereasoner database bootstrap",
        "cleanup_bootstrap_identity",
        'build_service_account="${build_service_account##*/}"',
        "deploy/gcp/build_context.py --target release --output",
        'status --porcelain --untracked-files=all',
        "engine.release_smoke",
        # The smoke's text vectors come from Gemini Embedding 2 on Vertex AI in the deployment's project.
        "KB_PG_USER=${serving_role},GOOGLE_CLOUD_PROJECT=${PROJECT_ID}",
        "--datasets,iana_country",
        'expected 401',
        "--target chat",
        "--target hosting",
        "cloudbuild.hosting.yaml",
        "roles/firebase.admin",
        "HOSTING_SITE_ID",
        "_HOSTING_SITE=${HOSTING_SITE}",
        "firebasehosting.googleapis.com/v1beta1/projects/${PROJECT_ID}/sites/${HOSTING_SITE_ID}",
    ):
        assert required in deploy
    assert "prompt_and_store_chat_key" not in deploy
    assert "cleanup_chat_secret" not in deploy
    # Gemini is the only external model and always on: the installer passes no model provider and no switch.
    assert "anthropic" not in deploy.lower() and "llm_provider" not in deploy
    assert "external_llm" not in deploy.lower()
    assert "Type %s to continue" in deploy
    assert "gcloud auth login --update-adc" in deploy
    assert "--allow-unauthenticated" not in deploy
    seed_import = _text("db/sync/community_seed_import.py")
    assert '"SET transaction_timeout = 0;"' in seed_import
    assert '"--clean", "--if-exists"' in seed_import
    assert 'startswith(b"\\\\restrict")' in seed_import
    assert 'startswith(b"\\\\unrestrict")' in seed_import
    assert 'b"DROP SCHEMA PUBLIC"' in seed_import
    assert 'b"CREATE SCHEMA PUBLIC"' in seed_import
    assert 'b"DROP SCHEMA IF EXISTS PUBLIC"' in seed_import
    assert 'b"CREATE SCHEMA IF NOT EXISTS PUBLIC"' in seed_import
    assert 'b"DROP SCHEMA KNOWLEDGEBASE"' in seed_import
    assert 'b"CREATE SCHEMA KNOWLEDGEBASE"' in seed_import
    assert '"psql", "--set=ON_ERROR_STOP=1"' in seed_import
    hosting = _text("cloudbuild.hosting.yaml")
    assert "hosting:sites:create \"${_HOSTING_SITE}\"" in hosting
    assert "site.site = process.env.HOSTING_SITE" in hosting
    assert "firebase deploy" in hosting and "--only=hosting" in hosting
    terraform = _text("infra/main.tf")
    assert 'resource "google_cloud_run_v2_job" "retention_cleanup"' in terraform
    assert 'command = ["python", "-m", "engine.retention_cleanup"]' in terraform
    retention = terraform.split(
        'resource "google_cloud_run_v2_job" "retention_cleanup"', 1
    )[1].split('resource "google_cloud_run_v2_job_iam_member"', 1)[0]
    for dependency in (
        "google_project_iam_member.run_cloudsql",
        "google_secret_manager_secret_iam_member.run_serving_db_password",
        "google_secret_manager_secret_version.serving_db_password",
        "google_project_iam_member.run_rtdb",
    ):
        assert dependency in retention
    artifact_registry = terraform.split(
        'resource "google_artifact_registry_repository" "engine"', 1
    )[1].split('resource "google_sql_database_instance"', 1)[0]
    assert "run_cloudsql" not in artifact_registry

    ci = _text(".github/workflows/ci.yml")
    assert "sed -i 's/backend \"gcs\" {}/backend \"local\" {}/'" in ci
    assert 'zz_ci_override.tf' not in ci


def test_a_fresh_install_refreshes_exchange_rates_after_the_seed():
    """Regression for an OBSERVED launch-test failure (2026-10-08, v0.3.2 on a brand-new project): the seed's
    exchange rates end CARRY_FORWARD_DAYS after it was built, and the daily refresh first runs at 16:30 UTC, so
    "total amount in France in US dollars" found no rows on install day. The installer runs the deployment's one
    refresh job (infra/main.tf) once, after the seed import and before the install smoke."""
    deploy = _text("deploy/gcp/deploy.sh")
    infra = _text("infra/main.tf")
    assert 'name                = "${var.service_name}-ecb-rates-refresh"' in infra
    assert '"-var=service_name=${SERVICE_NAME}"' in deploy
    refresh = 'gcloud run jobs execute "${SERVICE_NAME}-ecb-rates-refresh" --project="$PROJECT_ID" --region="$REGION" --wait'
    bootstrap = 'gcloud run jobs execute "$BOOTSTRAP_JOB"'
    smoke = 'gcloud run jobs execute "$SMOKE_JOB"'
    assert deploy.count(refresh) == 1
    assert deploy.index(bootstrap) < deploy.index(refresh) < deploy.index(smoke)


def test_release_smoke_rejects_a_non_reasoning_or_wrong_numeric_answer():
    from engine.release_smoke import _assert_reasoning_result

    _assert_reasoning_result({"result": {"rows": [["3.3"]]}})
    for result in (
        {"error": "planner failed", "result": {"rows": [["3.3"]]}},
        {"clarify": "which amount?", "result": {"rows": [["3.3"]]}},
        {"result": {"rows": [["3.3000000000000003"]]}},
    ):
        try:
            _assert_reasoning_result(result)
        except RuntimeError:
            pass
        else:
            raise AssertionError("invalid release-smoke answer was accepted")


def test_release_smoke_checks_current_chat_migration():
    smoke = _text("engine/release_smoke.py")
    for column in ("source_bytes", "state_bytes", "last_active_at", "expires_at"):
        assert column in smoke
    assert "INSERT INTO chat.conversation" in smoke
    assert "DELETE FROM chat.conversation" in smoke


def test_release_smoke_runs_a_request_delivered_twice_on_postgres():
    # A refused turn write is rare, so the release smoke is the one gate that runs TurnStore._withdraw's statements
    # on PostgreSQL as the serving role (the Accuracy review of 1ad6eec4, 2026-12-17), and removes its fixture user.
    smoke = _text("engine/release_smoke.py")
    run = smoke.split("def run() -> dict:", 1)[1]
    assert "_turn_withdrawal()" in run
    withdrawal = smoke.split("def _turn_withdrawal() -> dict:", 1)[1].split("def run() -> dict:", 1)[0]
    for case in ("doubled_create", "modify_in_order", "modify_reversed", "follow_up", "named_elsewhere",
                 "other_analysis"):
        assert f'outcomes["{case}"]' in withdrawal
    cleanup = withdrawal.split("finally:", 1)[1]
    for table in ("chat.user_conversation", "chat.conversation", "chat.user_profile"):
        assert f"DELETE FROM {table} WHERE" in cleanup


def test_serving_identity_cannot_read_the_admin_database_secret():
    terraform = _text("infra/main.tf")
    assert 'resource "google_secret_manager_secret_iam_member" "run_db_password"' not in terraform
    sync_binding = terraform.split(
        'resource "google_secret_manager_secret_iam_member" "sync_db_password"', 1
    )[1].split("}", 1)[0]
    assert "google_service_account.sync.email" in sync_binding
    api = terraform.split('resource "google_cloud_run_v2_service" "api"', 1)[1].split(
        'resource "google_cloud_run_v2_service_iam_member"', 1
    )[0]
    assert "google_secret_manager_secret.db_password.secret_id" not in api


def test_public_build_needs_no_hugging_face_secret():
    dockerfile = _text("Dockerfile")
    cloudbuild = _text("cloudbuild.yaml")
    assert "id=hf_token" not in dockerfile
    assert "HF_TOKEN" not in cloudbuild
    assert "engine.fetch_weights" in _text("deploy/gcp/deploy.sh")


def test_the_builds_gates_read_own_data_questions_with_the_engines_key():
    """The offline gate and the product suite send own-data questions to the Decisions API as the served engine does
    (engine/llm.py decide), so the build reads one secret, the engine's Gemini API key, and the deploy creates that
    key before the build and lets the build read it: a first install builds before its full apply."""
    import re
    cloudbuild = _text("cloudbuild.yaml")
    secrets = re.findall(r"versionName: projects/\$\{PROJECT_ID\}/secrets/([^/]+)/versions/latest", cloudbuild)
    assert secrets == ["${_GEMINI_SECRET}"], secrets
    assert "_GEMINI_SECRET: prereasoner-api-gemini-api-key" in cloudbuild
    steps = cloudbuild.split("  - id: ")
    offline = next(step for step in steps if step.startswith("regress-offline"))
    product = next(step for step in steps if step.startswith("live-product-suite"))
    assert "secretEnv: ['GOOGLE_API_KEY']" in offline and "- GOOGLE_API_KEY" in offline
    assert "secretEnv: ['GOOGLE_API_KEY']" in product
    suite = _text("deploy/gcp/run_product_suite.sh")
    assert suite.count("--env GOOGLE_API_KEY") == 2, "the live suites and the HTTP smoke server both read through the API"
    deploy = _text("deploy/gcp/deploy.sh")
    bootstrap = deploy[deploy.index("-target=google_project_service.apis"):deploy.index("cache_dir=")]
    assert "-target=google_secret_manager_secret_version.gemini_api_key" in bootstrap
    build = deploy.index("--config=\"$BUILD_CONTEXT/cloudbuild.yaml\"")
    grant = deploy.index('gcloud secrets add-iam-policy-binding "${SERVICE_NAME}-gemini-api-key"')
    assert grant < build and "roles/secretmanager.secretAccessor" in deploy[grant:build]
    assert "_GEMINI_SECRET=${SERVICE_NAME}-gemini-api-key" in deploy[build - 400:build + 400]
    infra = _text("infra/main.tf")
    assert 'secret_id = "${var.service_name}-gemini-api-key"' in infra


def test_chat_image_copy_list_and_build_context_agree():
    """Regression for an OBSERVED two-build failure (2026-09-07): engine/request_timing.py was added
    to Dockerfile.orchestrator's COPY but not deploy/gcp/build_context.py's CHAT_ALLOWLIST, so the
    docker build died on COPY inside Cloud Build. The two curated lists describe the SAME lean image
    and must name the same engine modules; either one drifting breaks the build (best case) or boots
    a crashing container (worst case, if COPY silently succeeded on a stale context)."""
    import re
    dockerfile = _text("Dockerfile.orchestrator")
    copy_line = next(line for line in dockerfile.splitlines()
                     if line.startswith("COPY engine/") and "/app/engine/" in line)
    copied = set(re.findall(r"engine/[a-z_]+\.py", copy_line))
    from deploy.gcp.build_context import SOURCE_CHAT_ALLOWLIST
    allowed = {entry for entry in SOURCE_CHAT_ALLOWLIST if entry.startswith("engine/")}
    assert copied == allowed, (
        f"Dockerfile.orchestrator COPY and build_context SOURCE_CHAT_ALLOWLIST disagree — "
        f"only in COPY: {sorted(copied - allowed)}; only in allowlist: {sorted(allowed - copied)}")


def test_the_chat_image_answers_on_its_own_files():
    """Regression for an OBSERVED chat build failure (2026-12-16): every one-value reply names the currency a served
    conversion is in (engine/answer_presentation.py output_currency), which imported engine.calculations.registry
    inside the function for the statuses a calculation is served at (5294ce14, 2026-12-15). The lean chat image holds
    no engine/calculations, so the build's own orchestrator suite failed on every engine call ("No module named
    'engine.calculations'") and no chat image could be built. The hermetic suite never saw it: the checkout holds
    every module, and the orchestrator suite skips without Vertex AI. Here the chat's modules are imported, and a
    converted total rendered, in a folder holding only what Dockerfile.orchestrator copies."""
    import os
    import shutil
    import subprocess
    dockerfile = _text("Dockerfile.orchestrator")
    copy_line = next(line for line in dockerfile.splitlines()
                     if line.startswith("COPY engine/") and "/app/engine/" in line)
    probe = (
        "import mcp_server.engine_client, mcp_server.server, orchestrator.orchestrator, orchestrator.server\n"
        "from engine.answer_presentation import terminal_reply\n"
        "print(terminal_reply({'status': 'answered', 'answer': {'columns': ['total'], 'rows': [['940.75']]},\n"
        "    'calculations': [{'specification': 'currency', 'status': 'partial', 'realization': 'converted',\n"
        "                      'target': 'usd'}]}))\n")
    with tempfile.TemporaryDirectory() as folder:
        for source in re.findall(r"engine/[a-z_]+\.py", copy_line):
            (Path(folder) / source).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / source, Path(folder) / source)
        for package in ("mcp_server", "orchestrator"):
            shutil.copytree(ROOT / package, Path(folder) / package, ignore=shutil.ignore_patterns("__pycache__"))
        for line in dockerfile.splitlines():                  # the image's other files: the upload limits' definition
            other = re.fullmatch(r"COPY (web/\S+) /app/(\S+)", line)
            if other:
                assert other[1] == other[2], line
                (Path(folder) / other[1]).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / other[1], Path(folder) / other[1])
        environment = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
        result = subprocess.run([sys.executable, "-c", probe], cwd=folder, env=environment, capture_output=True,
                                text=True, timeout=300)
    assert result.returncode == 0, f"the chat image's own files fail: {result.stderr[-1500:]}"
    assert result.stdout.strip().splitlines()[-1] == "940.75 USD", result.stdout[-500:]


def test_both_images_carry_the_upload_limits_and_no_other_page_file():
    """Section 25, K4 (2026-12-20): engine/request_validation.py reads the upload limits' one definition,
    web/public/lib/upload-limits.js, at import, so an image without it does not start. .dockerignore left all of web/
    out and the chat's build context held none of it: both images' COPY of it would have failed in Cloud Build. The
    ignore file keeps that one file of web/ and nothing else (read as Docker reads it: the last pattern a path or one of
    its folders matches decides), and both contexts hold it."""
    import fnmatch

    from deploy.gcp.build_context import target_allowlist
    patterns = [line.strip() for line in _text(".dockerignore").splitlines() if line.strip() and not line.startswith("#")]

    def ignored(path):
        out = False
        parts = path.split("/")
        for pattern in patterns:
            negated, glob = pattern.startswith("!"), pattern.lstrip("!")
            if any(fnmatch.fnmatchcase("/".join(parts[:end]), glob) for end in range(1, len(parts) + 1)):
                out = not negated
        return out

    assert not ignored("web/public/lib/upload-limits.js")
    for other in ("web/public/index.html", "web/public/lib/workbook.js", "web/public/office/sheets/sidebar.js",
                  "web/tests/early_sync.test.js", "web/firebase.json", "tests/test_release.py", "training/archive.py"):
        assert ignored(other), other
    assert not ignored("engine/request_validation.py") and not ignored("orchestrator/server.py")
    for target in ("release", "chat"):
        listed = target_allowlist(target)
        assert "web/public/lib/upload-limits.js" in listed or "web" in listed, target
    for image in ("Dockerfile", "Dockerfile.orchestrator"):
        assert "COPY web/public/lib/upload-limits.js /app/web/public/lib/upload-limits.js" in _text(image).splitlines(), image


def test_uninstall_actually_removes_the_billable_deployment():
    """Regression for an OBSERVED uninstall failure (2026-09-16): `deploy.sh --destroy` aborted
    with three errors and left a running db-perf-optimized Cloud SQL instance behind, after
    telling the operator the deployment was removed. Three independent causes:

    1. Terraform reads `deletion_protection` from STATE, so passing -var=deletion_protection=false
       to `destroy` alone leaves the guard armed -- it must be applied first.
    2. `google_sql_user` tried to DROP ROLE ahead of the instance, which PostgreSQL refuses while
       the seeded database still has objects owned by that role (362 for postgres, 97 for serving).
    3. After a partial destroy the root outputs are gone, so the `image` output guard reported
       "no deployment exists" and refused to clean up the survivors.

    An uninstall that silently leaves the most expensive resource running is worse than one that
    fails loudly, so all three paths are contract-tested."""
    deploy = _text("deploy/gcp/deploy.sh")
    destroy = deploy.split("destroy_deployment() {", 1)[1].split("\n}", 1)[0]
    # (1) the protection-clearing apply must run BEFORE the destroy.
    apply_at = destroy.find('apply -auto-approve -input=false "${unprotect[@]}"')
    destroy_at = destroy.find('destroy -auto-approve -input=false "${variables[@]}"')
    assert apply_at > 0 and destroy_at > apply_at, \
        "the uninstall must clear deletion_protection with an apply before destroying"
    # (3) a missing output must not be read as "nothing to destroy".
    assert "state list" in destroy, \
        "the uninstall must fall back to remaining state when the outputs are gone"
    # (2) the roles are abandoned with the instance instead of being dropped first.
    terraform = _text("infra/main.tf")
    for role in ('resource "google_sql_user" "postgres"', 'resource "google_sql_user" "serving"'):
        block = terraform.split(role, 1)[1].split("\n}", 1)[0]
        assert 'deletion_policy = "ABANDON"' in block, f"{role} would block the instance delete"


def test_seed_restore_builds_the_vector_index_in_memory():
    """Regression for an OBSERVED 35-minute install (2026-09-16). A dump carries index
    DEFINITIONS, never contents, so every restore rebuilds knowledgebase."words" HNSW graph --
    623,396 rows x 384 dimensions, ~957 MB of vectors. Measured on the real seed:

      - db-g1-small (1.7 GB), Cloud SQL default maintenance_work_mem : 31 minutes
      - raising maintenance_work_mem there                            : fails, "could not resize
        shared memory segment", because pgvector builds HNSW in PARALLEL and a parallel build
        allocates that memory in SHARED memory
      - db-custom-2-7680 (7.5 GB), SERIAL build, 2 GB allocation      : 3.5 minutes
      - ivfflat instead of HNSW                                       : 43 seconds, but returned
        NO ROW for ~1% of the FILTERED nearest-neighbour lookups engine/entities.py relies on

    So the installer buys memory rather than trading away recall, and the restore must ask for
    that memory serially. Either half alone reverts to the 31-minute build."""
    seed_import = _text("db/sync/community_seed_import.py")
    assert 'SET max_parallel_maintenance_workers = 0;' in seed_import, \
        "a parallel pgvector build allocates maintenance_work_mem in shared memory and fails"
    assert "SET maintenance_work_mem = '2GB';" in seed_import
    deploy = _text("deploy/gcp/deploy.sh")
    assert "-var=db_tier=db-custom-2-7680" in deploy, \
        "the Community tier must be pinned by the installer, not by the shared infra default"
    # The reference deployment runs db-g1-small from the default; moving it would resize production.
    tier = _text("infra/variables.tf").split('variable "db_tier"', 1)[1].split("\n}", 1)[0]
    assert 'default     = "db-g1-small"' in tier
    # HNSW is the index the engine's filtered NN queries depend on; ivfflat is not a substitute.
    assert "hnsw" in _text("db/init.sql")


def test_database_edition_is_stated_so_a_trial_is_not_20x_overprovisioned():
    """Regression for an OBSERVED cost-and-capacity defect (2026-09-16): `edition` was never set,
    so the API resolved it to ENTERPRISE_PLUS, which rejects every shared-core tier -- forcing
    db-perf-optimized-N-2 on a guided install that calls itself cost-aware. That is roughly 20x
    the machine the reference deployment actually serves the FULL world DB from, and its regional
    capacity shortage failed a fresh install with "The zone or region does not have sufficient
    resources"."""
    variables = _text("infra/variables.tf")
    main = _text("infra/main.tf")
    assert 'variable "db_edition"' in variables, "the edition must be explicit, never inferred"
    edition = variables.split('variable "db_edition"', 1)[1].split("\n}", 1)[0]
    assert 'default     = "ENTERPRISE"' in edition
    tier = variables.split('variable "db_tier"', 1)[1].split("\n}", 1)[0]
    assert "db-perf-optimized" not in tier, "a one-click trial must not default to Enterprise Plus"
    assert "edition           = var.db_edition" in main or "edition = var.db_edition" in main
    # The installer must not quietly reintroduce the expensive tier.
    assert "db-perf-optimized" not in _text("deploy/gcp/deploy.sh")


def test_first_install_survives_cloud_build_permission_propagation():
    """Regression for an OBSERVED first-install failure (2026-09-16): the installer enables the
    Cloud Build API and submits a build seconds later, and the submission was rejected with
    PERMISSION_DENIED before the grant became effective. The identical command succeeded minutes
    later with nothing changed, proving propagation rather than a missing role. A re-install never
    sees it because the API is already on -- the same blind spot as the bootstrap identity race.

    The retry must be narrow: a build that actually ran and FAILED has to surface immediately,
    never be silently run again."""
    deploy = _text("deploy/gcp/deploy.sh")
    assert "submit_build()" in deploy
    # Every real submission goes through the helper; only the helper calls gcloud directly.
    assert deploy.count("gcloud builds submit") == 1, \
        "a build submission bypasses the propagation retry"
    assert deploy.count("submit_build \"$") == 3, \
        "expected the engine, chat and hosting builds to share one submit path"
    # Narrow by construction: retry only on the propagation denial.
    assert "PERMISSION_DENIED" in deploy
    assert 'die "Cloud Build failed"' in deploy, \
        "a genuine build failure must abort instead of retrying"
    assert "tee" in deploy, "the live build log must keep streaming while failures are classified"


def test_first_install_waits_for_the_bootstrap_identity_to_resolve():
    """Regression for an OBSERVED first-install failure (2026-09-16): `gcloud iam
    service-accounts create` returns before the new identity resolves in the policy APIs, so the
    binding on the next line aborted the install with "Service account ... does not exist".

    Only a FIRST install is exposed, because a re-run finds the account already there and never
    waits. That is precisely the path every new user takes and the one path repeated test runs
    against an existing deployment never exercised."""
    deploy = _text("deploy/gcp/deploy.sh")
    assert "grant_bootstrap_role()" in deploy
    # Fold shell line continuations so each binding is one statement.
    joined = re.sub(r"\\\n\s*", " ", deploy)
    grants = [line.strip() for line in joined.splitlines()
              if "add-iam-policy-binding" in line and "${BOOTSTRAP_SA}" in line
              and "remove-iam-policy-binding" not in line]
    assert grants, "the bootstrap identity bindings disappeared"
    unguarded = [line for line in grants if not line.startswith("grant_bootstrap_role")]
    assert not unguarded, f"bootstrap role bound without the propagation retry: {unguarded}"
    assert len(grants) == 2, f"expected the Cloud SQL and secret bindings, got {grants}"
    # A bounded retry that still fails loudly, never an unbounded wait or a silent skip.
    assert 'die "could not grant' in deploy


def test_community_install_provisions_an_auth_provider_it_can_actually_enable():
    """A Community install must need ZERO console configuration, and Google sign-in cannot meet
    that bar. Measured on a fresh project (pr-ce-probe-0916, 2026-09-16):

      - enabling the google.com provider returns "INVALID_CONFIG : client_id cannot be empty";
      - creating a Web app does not auto-provision an OAuth client;
      - the only documented OAuth-client-creation API (IAP brands) answers
        "Project must belong to an organization", so a personal account cannot use it;
      - enabling ANONYMOUS sign-in is a single PATCH that succeeds.

    So the installer enables anonymous auth and tells the client to use it. The uid and ID token
    stay real, so tenant isolation and the engine's Bearer check are untouched."""
    release = _text("deploy/gcp/hosting_release.js")
    assert "signIn.anonymous.enabled" in release
    assert "identityPlatform:initializeAuth" in release, \
        "a provider cannot be enabled before Auth is initialized"
    assert "const authProvider = process.env.HOSTING_AUTH_PROVIDER || 'anonymous'" in release and 'JSON.stringify(authProvider)' in release, \
        "the generated client config must select the provider the install actually enabled"
    # Enabling must be fatal, never best-effort: a deployment whose provider is off cannot sign in.
    assert "enabling anonymous sign-in failed" in release
    # The release stage must actually run it, and it must ship in the build context.
    assert "node deploy/gcp/hosting_release.js" in _text("cloudbuild.hosting.yaml")
    from deploy.gcp.build_context import SOURCE_HOSTING_ALLOWLIST
    assert "deploy/gcp/hosting_release.js" in SOURCE_HOSTING_ALLOWLIST, \
        "the release script would be missing from the Cloud Build source archive"

    config = _text("web/public/lib/config.js")
    # The reference deployment keeps Google sign-in; only the generated Community copy switches.
    assert 'export const AUTH_PROVIDER = "google";' in config
    # THE SUBTLE ONE: the hosting build rewrites exactly the span between these two markers. If
    # AUTH_PROVIDER ever drifts outside it, a Community install would silently publish "google"
    # and every deployment would be unable to sign in again -- the original launch blocker.
    start = config.index("const HOSTING_DOMAINS =")
    end = config.index("// Google Picker credentials", start)
    assert "AUTH_PROVIDER" in config[start:end], \
        "AUTH_PROVIDER sits outside the block the hosting release regenerates"

    client = _text("web/public/lib/firebase-init.js")
    assert "signInAnonymously" in client
    assert "AUTH_PROVIDER" in client, "the client must honour the provider the install enabled"


def test_hosting_release_authorizes_its_own_sign_in_domains():
    """Regression for an OBSERVED launch blocker (2026-09-16): the hosting release created
    <site>.web.app and pinned the client's authDomain to it, but never added that origin to
    Firebase Auth's authorized domains. Pressing Ask on community-v4-test2.web.app failed with
    auth/unauthorized-domain, so the default prompt could not run at all. A deployment-scoped
    site is ALWAYS a domain the project has never seen, so this broke every Community install;
    the reference deployment only worked because its domains were authorized by hand long ago."""
    release = _text("deploy/gcp/hosting_release.js")
    assert "identitytoolkit.googleapis.com/admin/v2/projects/" in release
    assert "?updateMask=authorizedDomains" in release
    assert 'method: "PATCH"' in release
    # PATCH replaces the whole list, so the install must merge and never revoke an origin it did
    # not create (a custom domain, localhost, or another deployment's site).
    assert "trusted.concat(missing)" in release
    # ONE definition of this deployment's origins feeds BOTH the authorization and the client
    # config; a second copy would let the trusted set and the pinned authDomain drift apart.
    assert release.count('[hostingSite + ".web.app", hostingSite + ".firebaseapp.com", ...customDomains]') == 1
    assert "JSON.stringify(hostingDomains)" in release
    # Publishing a UI that cannot sign in is worse than failing the release.
    assert "process.exit(1)" in release


def test_cloud_build_steps_stay_within_the_argument_limit():
    """Regression for an OBSERVED release failure (2026-09-16): a Cloud Build step argument is
    capped at 10000 characters, and the hosting step's inline script grew to 10256 -- so the
    release died with "build step 0 arg 1 too long" AFTER the 35-minute seed restore had already
    run. Inline scripts have no natural pressure to stay small, so the ceiling is asserted here
    rather than rediscovered at the most expensive possible moment."""
    import yaml

    limit = 10000
    for name in ("cloudbuild.yaml", "cloudbuild.hosting.yaml", "cloudbuild.orchestrator.yaml"):
        document = yaml.safe_load(_text(name))
        for index, step in enumerate(document.get("steps", [])):
            for position, argument in enumerate(step.get("args", []) or []):
                assert len(str(argument)) < limit, (
                    f"{name} step {index} arg {position} is {len(str(argument))} chars "
                    f"(limit {limit}); move the script into a file like "
                    f"deploy/gcp/hosting_release.js instead of growing it inline")

    # Extracting that script broke the line that RUNS it: an edit left a literal two-character
    # "\n" where a continuation belonged, so bash saw a command named "n" and the release died
    # with "n: command not found" -- again after the seed restore had already succeeded. Length
    # alone says nothing about whether the script is valid, so pin the invocation itself.
    script = yaml.safe_load(_text("cloudbuild.hosting.yaml"))["steps"][0]["args"][-1]
    invocations = [line for line in script.splitlines() if "hosting_release.js" in line]
    assert len(invocations) == 1, f"expected exactly one invocation, got {invocations}"
    assert "\\" not in invocations[0], (
        f"broken escape in the hosting_release.js invocation: {invocations[0]!r}")
    assert invocations[0].strip().endswith("node deploy/gcp/hosting_release.js")


def test_a_first_install_selects_the_web_app_it_just_created():
    """Regression for an OBSERVED first-install failure (2026-10-08, the v0.3.1 launch test on a brand-new
    project): the hosting step looked the Web app up with one script, and after creating the app with a
    second copy that wrote a boolean, so node threw ERR_INVALID_ARG_TYPE and the release failed after every
    other stage had deployed. One lookup runs before and after creating the app, and prints the id from
    `firebase apps:list WEB --json`."""
    import json
    import shutil
    import subprocess

    import yaml

    script = yaml.safe_load(_text("cloudbuild.hosting.yaml"))["steps"][0]["args"][-1]
    assert script.count("function findApp") == 1, "one Web app lookup, not a copy per path"
    assert script.count('web_app_id="$(find_web_app)"') == 2, "the lookup runs before and after creating the app"
    source = script.split("find_web_app() {", 1)[1].split("node <<'NODE'\n", 1)[1].split("\nNODE\n", 1)[0]
    node = shutil.which("node")
    assert node, "node runs the hosting step's lookup"
    created = {"platform": "WEB", "appId": "1:109248176822:web:656a39ede1b44f1e4dfc17",
               "displayName": "Prereasoner Web", "state": "ACTIVE"}
    with tempfile.TemporaryDirectory() as directory:
        listing = Path(directory, "firebase-web-apps.json")
        program = source.replace("/tmp/firebase-web-apps.json", listing.as_posix())

        def lookup(value):
            listing.write_text(json.dumps(value), encoding="utf-8")
            return subprocess.run([node, "-e", program], capture_output=True, text=True, check=True).stdout

        assert lookup({"status": "success", "result": [created]}) == created["appId"]
        assert lookup({"status": "success", "result": []}) == "", "no app yet: the step creates one"
        android = {"platform": "ANDROID", "appId": "1:109248176822:android:0123"}
        assert lookup({"status": "success", "result": [android, created]}) == created["appId"]


def test_marketing_button_opens_the_pinned_public_walkthrough():
    button = _text("deploy/gcp/button.html")
    start = button.index('href="') + len('href="')
    href = button[start:button.index('"', start)].replace("&amp;", "&")
    parsed = urlparse(href)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "shell.cloud.google.com"
    assert query["cloudshell_git_repo"] == [
        "https://github.com/ManiDoraisamy/prereasoner-data"
    ]
    assert query["cloudshell_git_branch"] == ["v0.4.1"]
    assert query["cloudshell_tutorial"] == ["deploy/gcp/cloudshell-tutorial.md"]
    assert 'target="_blank"' in button and 'rel="noopener noreferrer"' in button
    assert href in _text("README.md")


def test_a_shell_without_terraform_gets_the_pinned_release_checked_by_its_hash():
    """Cloud Shell no longer ships Terraform (2026-12-29): the README's button stopped at "terraform is required". The
    deployer fetches the version CI pins where none is installed and runs it only when its SHA-256 is HashiCorp's.
    Negative: a download of other bytes stops the install and leaves no terraform behind."""
    import shutil
    import stat
    import subprocess

    deploy = _text("deploy/gcp/deploy.sh")
    ci = _text(".github/workflows/ci.yml")
    version = re.search(r'readonly TERRAFORM_VERSION="([0-9.]+)"', deploy).group(1)
    assert f'terraform_version: "{version}"' in ci, "the deployer's Terraform is the one CI checks infra/ with"
    assert re.search(r'readonly TERRAFORM_ZIP_SHA256="[0-9a-f]{64}"', deploy)
    assert 'need "terraform"' not in deploy and "gcloud terraform python3" not in deploy
    assert deploy.index("\nensure_terraform\n") < deploy.index('terraform -chdir="$ROOT/infra" init')

    bash = shutil.which("bash")
    if sys.platform == "win32" or not bash or not shutil.which("python3"):
        print("  SKIP the download check needs a POSIX bash with python3")
        return
    start = deploy.index("die() {")
    end = deploy.index("\n}\n", deploy.index("ensure_terraform() {")) + 3
    with tempfile.TemporaryDirectory() as folder:
        tools = Path(folder) / "bin"
        tools.mkdir()
        for name, body in (("curl", 'while [ "$1" != "-o" ]; do shift; done; printf "not terraform" > "$2"\n'),
                           ("uname", '[ "$1" = "-s" ] && echo Linux || echo x86_64\n')):
            (tools / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
            (tools / name).chmod(stat.S_IRWXU)
        python_dir = str(Path(shutil.which("python3")).parent)
        script = deploy[start:end] + "\nensure_terraform\necho reached\n"
        run = subprocess.run([bash, "-c", script], capture_output=True, text=True,
                             env={"HOME": folder, "PATH": f"{tools}:{python_dir}:/usr/bin:/bin"})
        assert run.returncode != 0 and "reached" not in run.stdout, run
        assert "does not match its published SHA-256" in run.stderr, run.stderr
        assert not list(Path(folder).rglob("terraform")), "a download that failed its hash left a terraform behind"


def test_the_uninstall_removes_its_hosting_site_and_says_when_it_cannot():
    """CE-GCP-001 (2026-12-29): every uninstall left the deployment's Firebase Hosting site serving. Its DELETE carried a
    user's gcloud token without the project as its quota project, the Hosting API answered 403 "requires a quota
    project", and `|| true` hid it. Negative: a refused delete is reported, and a failed run never removes the site,
    since the same run upgrades a working deployment."""
    import shutil
    import stat
    import subprocess

    deploy = _text("deploy/gcp/deploy.sh")
    start = deploy.index("remove_hosting_site() {")
    function = deploy[start:deploy.index("\n}\n", start) + 3]
    assert '--header "x-goog-user-project: ${PROJECT_ID}"' in function
    destroy = deploy.split("destroy_deployment() {", 1)[1].split("\n}", 1)[0]
    assert destroy.index('destroy -auto-approve') < destroy.index("remove_hosting_site")
    cleanup = deploy.split("cleanup_release() {", 1)[1].split("\n}", 1)[0]
    assert "remove_hosting_site" not in cleanup and "firebasehosting" not in cleanup, "a failed upgrade took the site down"

    bash = shutil.which("bash")
    if sys.platform == "win32" or not bash:
        print("  SKIP the delete check needs a POSIX bash")
        return
    with tempfile.TemporaryDirectory() as folder:
        tools = Path(folder)
        (tools / "gcloud").write_text("#!/bin/sh\necho user-token\n", encoding="utf-8")
        for name in ("gcloud",):
            (tools / name).chmod(stat.S_IRWXU)

        def run(curl_body):
            (tools / "curl").write_text("#!/bin/sh\n" + curl_body, encoding="utf-8")
            (tools / "curl").chmod(stat.S_IRWXU)
            script = function + "\nPROJECT_ID=pr-test\nHOSTING_SITE_ID=ce-site\nremove_hosting_site\necho done\n"
            return subprocess.run([bash, "-c", script], capture_output=True, text=True,
                                  env={"PATH": f"{tools}:/usr/bin:/bin"})

        hosting_api = 'case "$*" in *"x-goog-user-project: pr-test"*) printf 200 ;; *) printf 403 ;; esac\n'
        removed = run(hosting_api)
        assert removed.returncode == 0 and "done" in removed.stdout and not removed.stderr, removed
        refused = run("printf 403\n")
        assert "done" in refused.stdout, "a refused delete must not stop the uninstall"
        assert "ce-site was not removed (HTTP 403)" in refused.stderr, refused.stderr
        gone = run("printf 404\n")
        assert not gone.stderr, "a site already gone is not a failure"


TESTS = [
    test_bootstrap_plan_is_minimal_deterministic_and_non_shell,
    test_qid_world_projection_is_an_offline_atomic_transform,
    test_qid_world_rebuild_converges_a_legacy_text_column_to_its_declared_type,
    test_the_region_fill_holds_no_lock_on_settlement_while_it_reads_wikidata,
    test_the_city_rebuild_never_alters_the_settlement_staging_table,
    test_state_projection_builder_does_not_pull_the_model_runtime,
    test_state_projection_rebuild_is_atomic_and_reports_unresolved_rows,
    test_bootstrap_builds_every_table_the_maintenance_catalog_promises,
    test_bootstrap_replays_and_abstains_after_ready_version,
    test_bootstrap_records_failure_and_rejects_privileged_serving_role,
    test_seed_import_rebuilds_typed_qid_projections_before_granting_access,
    test_public_deployer_has_isolated_state_and_cost_safe_defaults,
    test_a_fresh_install_refreshes_exchange_rates_after_the_seed,
    test_release_smoke_rejects_a_non_reasoning_or_wrong_numeric_answer,
    test_release_smoke_checks_current_chat_migration,
    test_release_smoke_runs_a_request_delivered_twice_on_postgres,
    test_serving_identity_cannot_read_the_admin_database_secret,
    test_public_build_needs_no_hugging_face_secret,
    test_the_builds_gates_read_own_data_questions_with_the_engines_key,
    test_chat_image_copy_list_and_build_context_agree,
    test_the_chat_image_answers_on_its_own_files,
    test_both_images_carry_the_upload_limits_and_no_other_page_file,
    test_community_install_provisions_an_auth_provider_it_can_actually_enable,
    test_uninstall_actually_removes_the_billable_deployment,
    test_seed_restore_builds_the_vector_index_in_memory,
    test_database_edition_is_stated_so_a_trial_is_not_20x_overprovisioned,
    test_first_install_survives_cloud_build_permission_propagation,
    test_first_install_waits_for_the_bootstrap_identity_to_resolve,
    test_hosting_release_authorizes_its_own_sign_in_domains,
    test_cloud_build_steps_stay_within_the_argument_limit,
    test_a_first_install_selects_the_web_app_it_just_created,
    test_marketing_button_opens_the_pinned_public_walkthrough,
    test_the_uninstall_removes_its_hosting_site_and_says_when_it_cannot,
    test_a_shell_without_terraform_gets_the_pinned_release_checked_by_its_hash,
]


def main() -> None:
    failures = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\ncommunity deploy: {len(TESTS) - len(failures)} passed, {len(failures)} failed")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
