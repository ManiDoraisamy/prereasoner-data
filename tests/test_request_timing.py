"""test_request_timing.py — the phase-timing line must attribute correctly and change nothing.

Registered in tests/run_all.py. Covers what compileall and the composition suite cannot: that nested
spans are not double counted, that the line is emitted for a FAILED request as well as a successful
one, that instrumented calls return identical results, and that no user data reaches the log line.
"""
from __future__ import annotations

import io
import sys
import time
from contextlib import redirect_stdout

from engine import request_timing


def _capture(fn):
    """Run fn with stdout captured; return (result, printed_text)."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        result = fn()
    return result, buf.getvalue()


def _fields(line):
    """Parse one `[timing] tag k=v k=v` line into a dict."""
    parts = line.strip().split()
    return dict(p.split("=", 1) for p in parts[2:] if "=" in p)


def test_nested_spans_are_not_double_counted():
    """An outer span's _self_ms must exclude its children, so the _self_ms values partition the time."""
    def run():
        token = request_timing.begin("rid1")
        try:
            with request_timing.span("outer"):
                time.sleep(0.05)
                with request_timing.span("inner"):
                    time.sleep(0.10)
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    f = _fields(out)
    outer_total, outer_self = float(f["outer_ms"]), float(f["outer_self_ms"])
    inner_total = float(f["inner_ms"])
    # Sleeps are LOWER-bounded by the OS, so >= checks are runner-safe; upper bounds are not (a
    # loaded shared CI runner can stall any sleep by hundreds of ms), so the double-counting claim
    # is asserted STRUCTURALLY: self excludes the child exactly, whatever the wall clock did.
    assert inner_total >= 90, f"inner span too short: {inner_total}"
    assert outer_total >= 140, f"outer total should include the child: {outer_total}"
    assert outer_self >= 30, f"outer_self_ms should be at least the outer sleep: {outer_self}"
    # self = total - child by construction; each field is INDEPENDENTLY rounded to whole ms on the
    # log line, so three roundings can drift the reconstruction by up to 1.5ms.
    assert outer_self <= outer_total - inner_total + 2, "self must EXCLUDE the child entirely"
    assert abs((outer_self + inner_total) - outer_total) <= 2, "self + child reconstruct total (±rounding)"
    # A leaf span publishes ONE number (no redundant _self_ms).
    assert "inner_self_ms" not in f, "a leaf span must not print a _self_ms twin"


def test_repeated_span_reports_count_and_sum():
    """A repeated span self-counts — no explicit counter needed, and none may be double-added."""
    def run():
        token = request_timing.begin("rid2")
        try:
            for _ in range(3):
                with request_timing.span("sql"):
                    time.sleep(0.01)
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    f = _fields(out)
    assert f["sql_n"] == "3", f"three spans should report three statements: {f}"
    assert int(f["sql_ms"]) >= 25, f"three 10ms spans should sum: {f}"


def test_line_is_emitted_for_a_failed_request():
    """A request that raises is exactly the one whose phase split matters."""
    def run():
        token = request_timing.begin("rid3")
        try:
            try:
                with request_timing.span("serve"):
                    raise ValueError("boom")
            except ValueError:
                pass
            request_timing.emit("reason", status=500)
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    f = _fields(out)
    assert f["status"] == "500", f"failed request must report its status: {f}"
    assert "serve_ms" in f, "the span that raised must still be attributed"


def test_instrumentation_is_inert_outside_a_request():
    """No collector open => spans/counters are no-ops and emit prints nothing."""
    def run():
        with request_timing.span("orphan"):
            pass
        request_timing.count("orphan_n")
        request_timing.mark("orphan_mark", 1.0)
        request_timing.emit("t")
        return "value"

    result, out = _capture(run)
    assert result == "value", "wrapped code must still run and return"
    assert out == "", f"nothing should be logged outside a request: {out!r}"


def test_span_returns_the_wrapped_value_and_reraises():
    """Timing must not change results — the reason it is safe to leave on in production."""
    token = request_timing.begin("rid4")
    try:
        with request_timing.span("s"):
            value = sum(range(10))
        assert value == 45
        raised = False
        try:
            with request_timing.span("s2"):
                raise KeyError("original")
        except KeyError as e:
            raised = "original" in str(e)
        assert raised, "the original exception must propagate unchanged"
    finally:
        request_timing.end(token)


def test_no_user_data_in_the_line():
    """The line carries names, counts and durations only — it goes to ordinary container logs."""
    secret_question = "what is the total revenue for Acme Corp in France"
    def run():
        token = request_timing.begin("rid5")
        try:
            request_timing.count("upload_rows", 42)
            with request_timing.span("serve"):
                pass
            request_timing.emit("reason", status=200)
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    assert "Acme" not in out and secret_question not in out
    assert "upload_rows=42" in out, f"counts are fine, content is not: {out}"


def test_slow_sql_fingerprint_never_carries_uploaded_cells():
    """execute_values sends the uploaded-sheet INSERT as bytes, literals included. str() of bytes is its
    repr, whose escaped quotes the literal pattern never matched, so a slow upload logged the sheet's
    cells ('sql=b?management\\?single\\?...'; three production lines on 2026-09-24)."""
    from engine.pg import _sql_fingerprint

    statement = ('INSERT INTO "c_1"."bank" VALUES '
                 "('management','single',42,'it''s'),('admin.','married',7.5,'O''Brien')")
    for form in (statement, statement.encode("utf-8"), bytearray(statement.encode("utf-8"))):
        fingerprint = _sql_fingerprint(form)
        assert fingerprint == 'INSERT INTO "c_1"."bank" VALUES (?,?,?,?),(?,?,?,?)', (type(form), fingerprint)
    # A statement object whose repr is not SQL is named, never printed.
    class Composed:
        def __repr__(self):
            return "Composed([Literal(\"Holmes's pipe\")])"
    assert _sql_fingerprint(Composed()) == "<Composed>"


def test_unattributed_time_is_published():
    """Span self-times cover only instrumented work; the remainder must be visible, or the biggest
    span reads as 'the cost' while uninstrumented time hides."""
    def run():
        token = request_timing.begin("rid6")
        try:
            with request_timing.span("measured"):
                time.sleep(0.05)
            time.sleep(0.10)                              # deliberately outside every span
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    f = _fields(out)
    unattributed = float(f["unattributed_ms"])
    # Lower-bounded only: OS sleeps never undershoot, but a loaded CI runner can stretch them.
    assert unattributed >= 70, f"the ~100ms outside any span must show up: {unattributed}"
    total, measured = float(f["total_ms"]), float(f["measured_ms"])
    assert abs((measured + unattributed) - total) < 15, "self + unattributed should reconstruct total"


def test_span_count_and_explicit_count_share_one_key():
    """executemany adds statements beyond its single call; the count must ACCUMULATE, not print twice."""
    def run():
        token = request_timing.begin("rid7")
        try:
            with request_timing.span("sql"):
                pass
            request_timing.count("sql_n", 4)              # e.g. executemany sent 5 statements in 1 call
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    assert out.count("sql_n=") == 1, f"sql_n must appear exactly once: {out}"
    assert _fields(out)["sql_n"] == "5", f"1 span call + 4 extra statements = 5: {out}"


def test_single_call_phase_prints_no_count():
    def run():
        token = request_timing.begin("rid8")
        try:
            with request_timing.span("serve"):
                pass
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    assert "serve_n=" not in out, f"a once-only phase should not carry a count: {out}"


def test_an_event_counted_once_is_printed():
    """A counter printed only when it was not 1, so an event that happens once in a request was never seen: release
    95e2a7af's gate could not tell how often a call was made a second time, and
    `world_lookup_skipped` and `deterministic_python_fallback` had never printed. Only a span's own count is left out
    at 1."""
    def run():
        token = request_timing.begin("rid9")
        try:
            with request_timing.span("serve"):
                request_timing.count("world_lookup_skipped")
                request_timing.count("rows_n")            # no span is named `rows`: a counter of its own
            request_timing.emit("t")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    f = _fields(out)
    assert f.get("world_lookup_skipped") == "1" and f.get("rows_n") == "1", f"an event counted once must print: {out}"
    assert "serve_n=" not in out, f"a span that ran once still carries no count: {out}"


def test_request_id_can_be_adopted_after_parsing():
    def run():
        token = request_timing.begin("generated")
        try:
            request_timing.set_request_id("turn123_0")
            assert request_timing.request_id() == "turn123_0"
            request_timing.emit("reason")
        finally:
            request_timing.end(token)

    _, out = _capture(run)
    assert "rid=turn123_0" in out, f"the adopted id must be the one logged: {out}"


def test_the_latency_report_joins_each_turn_to_its_engine_calls_and_checks_the_budgets():
    """regress/latency.py: a chat turn joins the engine lines of its id (<turn>_<n>); a turn whose every call found its
    tables prepared is warm, one that prepared or waited is first, one with no engine call is chat-only; the warm
    budget (p50 3 s, p90 7 s) and the first question's 60 s are checked on the turns that ended ok."""
    import contextlib
    import io

    from regress import latency
    lines = [
        "[timing] chat rid=t1 total_ms=2500 status=ok llm_ms=1500 engine_call_ms=900",
        "[timing] reason rid=t1_0 total_ms=900 prepared_cached=1 serve_ms=800",
        "[timing] chat rid=t2 total_ms=40000 status=ok",
        "[timing] reason rid=t2_0 total_ms=38000 prepare_wait_ms=30000",
        "[timing] chat rid=t3 total_ms=1200 status=ok",
        "[timing] chat rid=t4 total_ms=90000 status=error",
        "[timing] reason rid=t4_0 total_ms=89000 prepare_table_ms=80000",
    ]
    turns = latency.turns(lines)
    assert {rid: latency.kind_of(turn) for rid, turn in turns.items()} == {"t1": "warm", "t2": "first", "t3": "chat-only", "t4": "first"}
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        held = latency.report(lines)
    assert held, out.getvalue()
    slow = lines + ["[timing] chat rid=t5 total_ms=61000 status=ok", "[timing] reason rid=t5_0 total_ms=60000 prepared_computed=1"]
    with contextlib.redirect_stdout(io.StringIO()):
        assert not latency.report(slow), "a first question over 60 s passed"
        warm = [f"[timing] chat rid=w{n} total_ms={8000 if n % 2 else 1000} status=ok" for n in range(10)]
        warm += [f"[timing] reason rid=w{n}_0 total_ms=500 prepared_cached=1" for n in range(10)]
        assert not latency.report(warm), "warm turns at p90 8 s passed"
    print("PASS: the latency report joins each turn to its engine calls and checks the budgets")


TESTS = [
    test_the_latency_report_joins_each_turn_to_its_engine_calls_and_checks_the_budgets,
    test_nested_spans_are_not_double_counted,
    test_repeated_span_reports_count_and_sum,
    test_line_is_emitted_for_a_failed_request,
    test_instrumentation_is_inert_outside_a_request,
    test_span_returns_the_wrapped_value_and_reraises,
    test_no_user_data_in_the_line,
    test_slow_sql_fingerprint_never_carries_uploaded_cells,
    test_unattributed_time_is_published,
    test_span_count_and_explicit_count_share_one_key,
    test_single_call_phase_prints_no_count,
    test_an_event_counted_once_is_printed,
    test_request_id_can_be_adopted_after_parsing,
]


def main():
    failures = 0
    for t in TESTS:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"{len(TESTS) - failures}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
