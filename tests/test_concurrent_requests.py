"""test_concurrent_requests.py — questions run in parallel on the one shared engine.

The engine served one question at a time behind a process-wide lock and answered "busy" after 15 s;
the lock is gone (DECISIONS.md, "Questions run in parallel and the engine scales out"). Each test runs
two requests at once and checks what the lock used to guarantee: neither reads or writes the other's
state. Registered in tests/run_all.py. Hermetic: stubs stand in for the model, the database and
firebase_admin. The live counterpart (two conversations at once on one planner) is
tests/test_geo.py section (F).
"""
from __future__ import annotations

import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch


def _run_together(*targets):
    """Run each target on its own thread, started together; re-raise the first failure."""
    errors = []

    def guarded(target):
        try:
            target()
        except BaseException as exc:                       # noqa: BLE001 — reported on the caller's thread
            errors.append(exc)

    threads = [threading.Thread(target=guarded, args=(target,)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads), "a request never finished"
    if errors:
        raise errors[0]


def test_two_questions_run_at_once_each_on_its_own_stream():
    """A second question waited behind the first on the lock and got 503 "busy" after 15 s. Two
    questions are now inside the model at once, and what deep code streams (the bridge build's
    cell→qid lookup) reaches its own request's trace node, never the other's."""
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server
    from engine.request_replay import DurableResponseReplay
    from engine.trace import ctx_emit
    from tests.test_request_limits import _RequestJobs

    meet = threading.Barrier(2, timeout=5)
    streams: dict[str, list] = {}

    class Model:
        def serve(self, tables, question, conversation, as_of, **_kwargs):
            meet.wait()                                    # returns only once both questions are inside
            ctx_emit("probe", question)
            return {"question": question, "result": {"columns": ["q"], "rows": [[question]]}, "error": None}

    def emitter(_uid, job):
        events = streams.setdefault(job, [])
        return lambda node, value, merge=False: events.append((node, value))

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]
    answers = {}

    def ask(principal, job, question):
        def run():
            body = json.dumps({"tables": [{"name": "orders", "data": "id,amount\n1,2\n"}],
                               "question": question, "jobId": job}).encode()
            request = urllib.request.Request(
                f"http://{host}:{port}/api/reason", data=body, method="POST",
                headers={"Authorization": "Bearer " + principal, "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=20) as response:
                answers[job] = (response.status, json.loads(response.read())["result"]["rows"])
        return run

    try:
        with (
            patch.object(server, "_verify_principal", lambda token, conversation=None: (token, token)),
            patch.object(server, "resolve_conversation", lambda *_args: "c_" + "0" * 32),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", emitter),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "WORLD_REPLAY", DurableResponseReplay()),
            patch("engine.pg._pg", _RequestJobs().connect),
        ):
            _run_together(ask("sub-a", "job_a", "total amount in France"),
                          ask("sub-b", "job_b", "total amount in Spain"))
    finally:
        httpd.shutdown()
    assert answers == {"job_a": (200, [["total amount in France"]]),
                       "job_b": (200, [["total amount in Spain"]])}, answers
    assert ("probe", "total amount in France") in streams["job_a"], streams["job_a"]
    assert ("probe", "total amount in Spain") in streams["job_b"], streams["job_b"]
    assert ("probe", "total amount in Spain") not in streams["job_a"], "one request streamed into another's node"
    assert ("probe", "total amount in France") not in streams["job_b"], "one request streamed into another's node"
    print("  PASS  two questions run at once, each streaming to its own node")


def test_each_request_sees_only_its_own_planner_state():
    """The request's connections, its question text and its typing buffer lived on the one shared planner:
    with two questions at once, one computed over and closed the connection of the other's conversation. Each
    request now writes and reads its own, and holds its own database (engine/prepared.py): one question's
    tables and bridges never reach another's."""
    from engine.knowledge_query import KnowledgeQuery
    from engine.prepared import current_database, scratch_database
    from engine.request_state import request_scope

    qw = KnowledgeQuery.__new__(KnowledgeQuery)            # the shared planner; no weights needed
    names = ("_rcn", "_rcn_used", "_kb_memo", "_typing_run")
    meet = threading.Barrier(2, timeout=5)
    seen = {}

    def request(tag):
        def run():
            with request_scope(), scratch_database() as database:
                for name in names:
                    setattr(qw, name, f"{tag}:{name}")
                database.load({"t": {"columns": ["tag"], "rows": [[tag]]}},
                              [{"table": "t", "name": "tag", "affinity": "TEXT"}])
                meet.wait()                                # the other request has written its own values
                rows = current_database().connection.execute("SELECT tag FROM t").fetchall()
                seen[tag] = ({name: getattr(qw, name) for name in names}, rows)
        return run

    _run_together(request("a"), request("b"))
    for tag in ("a", "b"):
        assert seen[tag] == ({name: f"{tag}:{name}" for name in names}, [(tag,)]), seen[tag]
    with request_scope():
        assert qw._rcn is None and qw._typing_run is None, "a new request starts empty"
    assert current_database() is None, "a request's database ends with it"
    print("  PASS  each request reads only the planner state and the database it wrote")


def test_a_request_local_value_is_never_read_through_a_reused_id():
    """Values are keyed by the instance's id: an object created where a freed one stood must not
    read the freed one's value."""
    import weakref

    from engine import request_state
    from engine.request_state import RequestLocal, request_scope

    class Holder:
        value = RequestLocal()

    with request_scope():
        fresh, freed = Holder(), Holder()
        stale = weakref.ref(freed)
        del freed
        # The freed object's value, stored under the id the fresh object now has.
        request_state._STATE.get()[(id(fresh), "value")] = (stale, "the freed object's value")
        assert fresh.value is None, "a new object read the value of the object freed before it"
    print("  PASS  a reused id never reads a freed object's value")


def test_a_request_closes_the_resolution_connection_it_opened():
    """The resolution connection was one per process and lived for hours. Each request now opens its
    own; the serve entry closes it when the request ends, also when the planner raises."""
    from engine import entities
    from engine.knowledge import KnowledgeReasoner
    from engine.request_state import request_scope

    class Connection:
        closed, autocommit = 0, False

        def close(self):
            self.closed = 1

    query = entities.EntityQuery.__new__(entities.EntityQuery)
    with request_scope(), patch.object(entities, "_pg", Connection):
        connection = query._rconn()
        assert query._rconn() is connection and connection.autocommit, "one connection serves the request"
        query.end_request()
        assert connection.closed and query._rcn is None

    import contextlib

    from engine import knowledge

    ended = []
    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    reasoner.qw = SimpleNamespace(end_request=lambda: ended.append(True))

    def fails(*_args, **_kwargs):
        raise RuntimeError("the planner failed")

    reasoner._serve = fails
    try:
        with patch.object(knowledge, "request_database", contextlib.nullcontext):
            reasoner.serve([], "total amount", "c_" + "0" * 32)
    except RuntimeError:
        pass
    assert ended == [True], "a request that failed left its connection open"
    print("  PASS  a request closes the resolution connection it opened")


def test_two_questions_over_one_table_prepare_it_once():
    """Concurrent questions share the process's preparations (engine/prepared.py). Two questions over a table
    being prepared, as when a client asks before its sync's background preparation ends, wait for the one
    preparation in progress: neither types and matches the cells again."""
    from engine import prepared

    computed = []
    meet = threading.Barrier(2, timeout=5)

    class Resolver:
        def prepare_table(self, table):
            computed.append(table["name"])
            time.sleep(0.2)                                # the other question arrives meanwhile
            return {"routes": [[table["name"], "city", "city"]]}

    preparations = prepared.Preparations()
    table = {"name": "customers", "columns": ["city"], "rows": [["Paris"], ["Lyon"]]}
    got = {}

    def ask(tag):
        def run():
            meet.wait()
            got[tag] = preparations.get(Resolver(), table)
        return run

    with patch.object(prepared.Knowledge, "versions", lambda self: ("world", "entity")):
        _run_together(ask("a"), ask("b"))
        again = preparations.get(Resolver(), {"name": "customers", "columns": ["city"],
                                              "rows": [["Paris"], ["Lyon"]]})
    assert computed == ["customers"], f"prepared {len(computed)} times"
    assert got["a"] is got["b"] is again, "both questions and a later one read the one preparation"
    assert got["a"].routes == {("customers", "city"): "city"}
    print("  PASS  two questions over one table prepare it once")


def test_a_preparation_a_failed_call_left_short_is_prepared_again():
    """engine/kb_columns.py decide_columns reads a Decisions call that fails as no answer: the cells it asked about match
    no word, and a column can fall under half and miss its table. The preparation computed so was cached for the
    process and stored for the conversation, so every later question there read the table without its join, unmarked,
    while another conversation's joined it (review of 2026-12-06). A preparation computed while a call went unanswered
    is its own request's alone; the next prepares it again and keeps what it reads."""
    from contextlib import nullcontext

    import engine.llm as llm
    from engine import prepared
    from engine.kb_columns import decide_columns

    calls, computed, stored = [], [], []

    def transport(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise llm.LLMUnavailable("Decisions call failed (TimeoutError)")
        return {"answers": {"c0": {"probabilities": {"w1": 1.0, "none": 0.0}}}, "tokens": 0}

    class Resolver:
        def prepare_table(self, table):
            computed.append(table["name"])
            chosen = decide_columns([("city", {"Pariss": ["Paris"]}, ())])[0]
            return {"routes": [[table["name"], "town", "city"]] if chosen.get("Pariss") == "Paris" else []}

    preparations = prepared.Preparations()
    table = {"name": "branches", "columns": ["town"], "rows": [["Pariss"], ["Lyon"]]}
    held = llm.DECISIONS_TRANSPORT
    llm.DECISIONS_TRANSPORT = transport
    try:
        with patch.object(prepared.Knowledge, "versions", lambda self: ("world", "entity")), \
                patch.object(prepared, "read_stored_records", lambda conversation, keys, version: {}), \
                patch.object(prepared, "store_record", lambda conversation, key, version, blob: stored.append(key)), \
                patch.object(prepared, "claim", lambda conversation, key, version: nullcontext(prepared.Claim())):
            first = preparations.get(Resolver(), table, "conv-1")
            assert first.routes == {} and stored == [], "the short preparation is neither stored nor kept"
            second = preparations.get(Resolver(), table, "conv-1")
            assert second.routes == {("branches", "town"): "city"} and len(stored) == 1
            assert preparations.get(Resolver(), table, "conv-1") is second and computed == ["branches", "branches"]
    finally:
        llm.DECISIONS_TRANSPORT = held
    print("  PASS  a preparation a failed call left short is prepared again")


def test_a_finished_program_never_lifts_a_running_programs_escalation():
    """A generated program's one-to-one relationship that finds several rows must fail, not pick a
    row. Each run set that escalation inside warnings.catch_warnings(), which saves and restores the
    process-wide filter list: the first program to finish removed it under the one still running."""
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SAWarning

    from engine.deterministic.emitter.py import GeneratedPackage
    from engine.deterministic.runtime import execute_python

    first_inside, second_inside, first_done = threading.Event(), threading.Event(), threading.Event()
    source = (
        "import warnings\n"
        "from sqlalchemy.exc import SAWarning\n"
        "class Analysis:\n"
        "    def __init__(self, session, row_limit=None):\n"
        "        self.events = __generated_manifest__['events']\n"
        "    def run(self):\n"
        "        first_inside, second_inside, first_done = self.events\n"
        "        if __generated_manifest__['role'] == 'first':\n"
        "            first_inside.set()\n"
        "            second_inside.wait(5)\n"
        "            return 'first'\n"
        "        first_inside.wait(5)\n"
        "        second_inside.set()\n"
        "        first_done.wait(5)\n"
        "        warnings.warn('Multiple rows returned with uselist=False for eagerly-loaded attribute', SAWarning)\n"
        "        return 'second'\n"
    )

    def package(role):
        return GeneratedPackage(files={"base.py": "", "analysis.py": source},
                                manifest={"slug": "probe", "entrypoint_class": "Analysis",
                                          "entrypoint_method": "run", "role": role,
                                          "events": (first_inside, second_inside, first_done)})

    bind = create_engine("sqlite://")
    outcome = {}

    def first():
        outcome["first"] = execute_python(package("first"), bind)
        first_done.set()

    def second():
        first_inside.wait(5)                               # the first program is running before this one starts
        try:
            outcome["second"] = execute_python(package("second"), bind)
        except SAWarning:
            outcome["second"] = "escalated"

    _run_together(first, second)
    assert outcome == {"first": "first", "second": "escalated"}, outcome
    print("  PASS  a finished program never lifts a running program's escalation")


def test_the_firebase_app_is_initialized_once_under_concurrent_requests():
    """The first requests after a start each found no firebase app and initialized one; the second
    initialize_app raised "The default Firebase app already exists" out of that request's auth."""
    from engine import trace

    state = {"app": None, "created": 0}

    def get_app():
        if state["app"] is None:
            time.sleep(0.05)                               # the other request checks in this window
            raise ValueError("no app")
        return state["app"]

    def initialize_app(options=None):
        if state["app"] is not None:
            raise ValueError("The default Firebase app already exists.")
        state["created"] += 1
        state["app"] = object()
        return state["app"]

    fake = SimpleNamespace(get_app=get_app, initialize_app=initialize_app)
    meet = threading.Barrier(2, timeout=5)

    def request():
        meet.wait()
        trace.ensure_app()

    with patch.dict(sys.modules, {"firebase_admin": fake}):
        _run_together(request, request)
    assert state["created"] == 1, state
    print("  PASS  the firebase app is initialized once under concurrent requests")


def test_a_question_reads_the_tab_in_view_and_a_failed_decisions_call_is_retryable():
    """The request's active sheet reaches the reasoner as the table it names (table_in_view), which the own-data path's
    records name as the tab in view, a tab named in no Latin letter too; and a Decisions call that fails (engine.llm.LLMUnavailable) answers a
    retryable 503, never a 500 and never an answer from a reading the API did not make."""
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from engine import server
    from engine.llm import LLMUnavailable
    from engine.request_replay import DurableResponseReplay
    from tests.test_request_limits import _RequestJobs

    seen = []

    class Model:
        def serve(self, tables, question, conversation, as_of, **kwargs):
            seen.append(kwargs.get("active_sheet"))
            if question == "down":
                raise LLMUnavailable("Decisions call failed (429)")
            return {"question": question, "result": {"columns": ["q"], "rows": [[1]]}, "error": None}

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    host, port = httpd.server_address[:2]

    def ask(question, job, **extra):
        body = json.dumps({"tables": [{"name": "Sales 2024", "data": "id,amount\n1,2\n"}], "question": question,
                           "jobId": job, **extra}).encode()
        request = urllib.request.Request(f"http://{host}:{port}/api/reason", data=body, method="POST",
                                         headers={"Authorization": "Bearer sub-a", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        with (
            patch.object(server, "_verify_principal", lambda token, conversation=None: (token, token)),
            patch.object(server, "resolve_conversation", lambda *_args: "c_" + "0" * 32),
            patch.object(server.master, "relevant_tables", lambda *_args: {"tables": [], "warnings": []}),
            patch.object(server, "emitter", lambda *_args: (lambda *a, **k: None)),
            patch.object(server, "MODEL", Model()),
            patch.object(server, "WORLD_REPLAY", DurableResponseReplay()),
            patch("engine.pg._pg", _RequestJobs().connect),
        ):
            answered = ask("total amount", "job_view", active_sheet="Sales 2024")
            plain = ask("total amount", "job_plain")
            tabs = [{"name": tab, "data": "id,amount\n1,2\n", "import": {
                "sourceSheet": tab, "sourceRange": "A1:B2", "sourceRows": {"encoding": "ranges", "count": 1, "ranges": [[0, 2, 1]]},
                "columnBindings": [{"name": "id", "column": "A"}, {"name": "amount", "column": "B"}]}} for tab in ("売上", "顧客")]
            named = ask("total amount", "job_named", tables=tabs, active_sheet="顧客")
            down = ask("down", "job_down")
    finally:
        httpd.shutdown()
    assert answered[0] == 200 and seen[0] == "sales_2024", (answered, seen)
    assert plain[0] == 200 and seen[1] is None, (plain, seen)
    assert named[0] == 200 and seen[2] == "t1", (named, seen)
    assert down[0] == 503 and down[1].get("retryable") is True, down
    print("  PASS  the tab in view reaches the reasoner; a failed Decisions call is a retryable 503")


def test_the_model_threads_are_the_instances_quota_in_either_cgroup() -> None:
    """Unstated, the process's model threads are its CPU quota (engine/compute.py cpu_threads), read in cgroup v2's
    cpu.max or cgroup v1's cfs files, as a container's --cpus sets them. Cloud Run's second generation has only v1, and
    cpu_threads read v2 alone and fell back to the CPU count (2026-12-12). No quota (v1's -1, v2's max) is the CPU count;
    PREREASONER_THREADS stated (Cloud Run's vCPUs, infra/main.tf) is that number."""
    import os
    import tempfile
    from pathlib import Path

    from engine.compute import cpu_threads

    def cgroup(root, v2=None, v1=None):
        root = Path(root)
        if v2 is not None:
            (root / "cpu.max").write_text(v2, encoding="utf-8")
        if v1 is not None:
            (root / "cpu").mkdir(exist_ok=True)
            (root / "cpu" / "cpu.cfs_quota_us").write_text(f"{v1[0]}\n", encoding="utf-8")
            (root / "cpu" / "cpu.cfs_period_us").write_text(f"{v1[1]}\n", encoding="utf-8")
        return root

    count = max(1, os.cpu_count() or 1)
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("PREREASONER_THREADS", None)
        cases = [(dict(v1=(817100, 100000)), 8), (dict(v1=(417100, 100000)), 4), (dict(v2="400000 100000\n"), 4),
                 (dict(v2="max 100000\n", v1=(300000, 100000)), 3), (dict(v1=(-1, 100000)), count),
                 (dict(v2="max 100000\n"), count), ({}, count)]
        for files, threads in cases:
            with tempfile.TemporaryDirectory() as root:
                assert cpu_threads(cgroup(root, **files)) == threads, (files, cpu_threads(Path(root)), threads)
        os.environ["PREREASONER_THREADS"] = "6"
        with tempfile.TemporaryDirectory() as root:
            assert cpu_threads(cgroup(root, v1=(817100, 100000))) == 6
    print("PASS: the model threads are the instance's quota in either cgroup")


def test_a_full_database_is_waited_out_while_the_budget_lasts():
    """The database refusing a connection because its slots are all taken was retried three times in 0.75 s, so a
    burst reached the person as an error (12 of 742 dev questions, 2026-12-15). The class: each message Postgres gives
    for a full database, refused more times than the old three attempts, inside a request's budget and outside any;
    a budget or a wait that runs out; a connection this process gives back while it waits; and every other failure
    kept as it was (an authentication error at once, a transient one three times)."""
    import psycopg2

    from engine import pg, request_deadline

    full = ["FATAL:  remaining connection slots are reserved for roles with the SUPERUSER attribute",
            "FATAL:  remaining connection slots are reserved for non-replication superuser connections",
            "FATAL:  sorry, too many clients already"]

    def attempts(messages, *, budget=None, given_back=None):
        calls, pauses = [], []
        clock = [0.0]

        class Returned:
            closed, idle = False, True

        def connect(**kw):
            assert kw["application_name"] == pg.application_name(), kw.get("application_name")
            calls.append(1)
            if len(calls) <= len(messages):
                raise psycopg2.OperationalError(messages[len(calls) - 1])
            return "a new connection"

        def sleep(seconds):
            pauses.append(seconds)
            clock[0] += seconds
            if given_back and len(pauses) == given_back:
                pg._POOL._idle.append((Returned(), clock[0]))

        with patch.object(pg.psycopg2, "connect", connect), patch.object(pg.time, "sleep", sleep), \
                patch.object(pg.time, "monotonic", lambda: clock[0]), \
                patch.object(request_deadline.time, "monotonic", lambda: clock[0]), \
                patch.object(pg, "kb_pg_password", lambda: "x"), patch.object(pg._POOL, "_idle", []):
            token = request_deadline.begin(budget) if budget is not None else None
            try:
                got = pg._pg()
            except (psycopg2.OperationalError, request_deadline.RequestTimedOut) as error:
                got = error
            finally:
                if token is not None:
                    request_deadline.end(token)
        return got, len(calls), pauses

    for message in full:
        for budget in (None, 3500):
            got, calls, pauses = attempts([message] * 9, budget=budget)
            assert got == "a new connection" and calls == 10, (message, budget, got, calls)
            assert max(pauses) <= pg._FULL_PAUSE_MAX and pauses == sorted(pauses), pauses
        # a budget that runs out first: the refusal is the error, after waiting what the budget held
        got, calls, pauses = attempts([message] * 50, budget=5)
        assert isinstance(got, psycopg2.OperationalError) and sum(pauses) <= 5 and calls > 3, (got, calls, pauses)
        # outside a request: waited up to _FULL_WAIT_SECONDS, then the error
        got, calls, pauses = attempts([message] * 500)
        assert isinstance(got, psycopg2.OperationalError) and pg._FULL_WAIT_SECONDS - pg._FULL_PAUSE_MAX <= sum(pauses) \
            <= pg._FULL_WAIT_SECONDS, (sum(pauses), calls)
    # a connection given back while it waits is taken at once
    got = attempts([full[0]] * 9, budget=3500, given_back=2)
    assert type(got[0]).__name__ == "Returned" and got[1] == 2, got
    # every other failure as before
    got, calls, _ = attempts(["FATAL:  password authentication failed for user x"] * 9, budget=3500)
    assert isinstance(got, psycopg2.OperationalError) and calls == 1, calls
    got, calls, _ = attempts(["could not connect to server: Connection refused"] * 9, budget=3500)
    assert isinstance(got, psycopg2.OperationalError) and calls == pg._CONNECT_ATTEMPTS, calls
    got, calls, _ = attempts(["could not connect to server: Connection refused"] * 2, budget=3500)
    assert got == "a new connection" and calls == 3, calls
    # each connection names its holder: the revision on Cloud Run, this machine's process elsewhere
    with patch.dict(pg.os.environ, {"K_REVISION": "prereasoner-api-00537-abc"}):
        assert pg.application_name() == "prereasoner-api-00537-abc"
    with patch.dict(pg.os.environ, {}, clear=True):
        assert pg.application_name().startswith("local ") and pg.application_name().endswith(str(pg.os.getpid()))
        assert len(pg.application_name()) <= 63
    print("  PASS  a full database is waited out while the budget lasts")


TESTS = [
    test_a_full_database_is_waited_out_while_the_budget_lasts,
    test_the_model_threads_are_the_instances_quota_in_either_cgroup,
    test_a_question_reads_the_tab_in_view_and_a_failed_decisions_call_is_retryable,
    test_two_questions_run_at_once_each_on_its_own_stream,
    test_each_request_sees_only_its_own_planner_state,
    test_a_request_local_value_is_never_read_through_a_reused_id,
    test_a_request_closes_the_resolution_connection_it_opened,
    test_two_questions_over_one_table_prepare_it_once,
    test_a_preparation_a_failed_call_left_short_is_prepared_again,
    test_a_finished_program_never_lifts_a_running_programs_escalation,
    test_the_firebase_app_is_initialized_once_under_concurrent_requests,
]


def main():
    failed, skipped = 0, 0
    for test in TESTS:
        try:
            test()
        except Exception as exc:                           # noqa: BLE001 — report every test
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\ntest_concurrent_requests: {len(TESTS) - failed - skipped} passed, {failed} failed, {skipped} skipped")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
