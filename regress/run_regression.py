"""Prereasoner regression gate — run BEFORE every deploy.

Two tiers, run together:
  * OFFLINE (always): the non-world text-to-SQL golden cases (regress/offline_cases.py), executed through the
    one own-data selection (engine/tables.py TableQuery.select_query) on a request database. No Postgres needed.
  * WORLD (iff KB_PG_PASSWORD): the golden cases that read the knowledgebase (regress/world_cases.py) against a
    seeded Postgres, through the served entry (city->country through the request's links, "total amount in France").
The offline run loads the knowledgebase-column reader and its word vectors (run_bundle_checks) from the image's
bundle, so a bundle serving cannot load fails the build.

Exit non-zero if ANY case regresses. Designed to be the test step in cloudbuild.yaml (runs inside the built
engine image, with the bundle serving loads).

  python -m regress.run_regression            # offline + (world if PG env set)
  python -m regress.run_regression --offline  # offline only
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")

def _nval(v):
    if v is None:
        return "∅"
    s = str(v).strip()
    try:
        return round(float(s.replace(",", "").lstrip("$").rstrip("%")), 3)
    except (ValueError, AttributeError):
        return s.lower()


def _flatset(rows):
    return {_nval(v) for r in (rows or []) for v in r}


class Engine:
    """The production own-data path, offline: the one served selection (engine/tables.py select_query, the Decisions
    path, whose calls need the deployment's key) and the rows of the program it chose, on a request database whose
    tables connect by their keys as serving connects them (engine/prepared.py link_tables; this tier has no
    knowledgebase, so no place, entity or money link)."""

    def __init__(self):
        from engine.tables import TableQuery
        self.enc = TableQuery()

    def run(self, tabs, q):
        from engine.prepared import link_tables, scratch_database

        norm, _fks = self.enc.ingest(tabs)
        with scratch_database() as database:
            link_tables(database, self.enc)
            selection = self.enc.select_query(q, norm)
        if not selection.pool:
            raise RuntimeError("planner: no valid AST candidate")
        if selection.candidate is None:
            raise RuntimeError("planner: the Decisions path asks back")
        sql = selection.candidate.sql
        ok, why = self.enc.guard(sql)
        if not ok:
            raise RuntimeError(f"guard: {why}")
        return [list(r) for r in selection.answer(selection.selected)], sql


def check(case, rows):
    fset = _flatset(rows)
    fails = []
    if "expect_scalar" in case:
        if not (rows and len(rows) == 1 and len(rows[0]) == 1 and _nval(rows[0][0]) == _nval(case["expect_scalar"])):
            fails.append(f"expected scalar {case['expect_scalar']}, got {rows}")
    if "forbid_scalar" in case:
        if rows and len(rows) == 1 and len(rows[0]) == 1 and _nval(rows[0][0]) == _nval(case["forbid_scalar"]):
            fails.append(f"got forbidden scalar {case['forbid_scalar']}")
    for v in case.get("expect_contains", []):
        if _nval(v) not in fset:
            fails.append(f"missing expected value {v!r}")
    if "expect_min_rows" in case and len(rows or []) < case["expect_min_rows"]:
        fails.append(f"expected >={case['expect_min_rows']} rows, got {len(rows or [])}")
    return fails


def run_unit_checks():
    """Deterministic invariants the build must hold: every module the container imports at boot imports, and the key
    head takes no measure column as a key by its values alone."""
    print("\n=== UNIT invariants ===")
    fails = []
    # STARTUP-IMPORT smoke: the container runs server.main(), which does `from engine.enrichment import ...`.
    # A mutable dataclass default that Python 3.11 (the container) rejects but local 3.14 accepts otherwise
    # builds a healthy-looking image that crashes at boot. Importing here — inside the built image, since this
    # gate runs in the container — turns that boot crash into a BUILD failure. (prop12 regression, 2026-08-18.)
    import importlib
    for _startup_module in (
        "engine.server",
        "engine.enrichment",
        "engine.domain_typing",
        "engine.domain_profiles",
    ):
        try:
            module = importlib.import_module(_startup_module)
            if _startup_module == "engine.enrichment":
                getattr(module, "EnrichmentRuntime")
            print(f"  ok   startup import {_startup_module}")
        except Exception as exc:  # noqa: BLE001
            fails.append(f"STARTUP import {_startup_module} failed at build: {type(exc).__name__}: {exc}")
    # (2c) the anti-fabrication guard: a repeating MEASURE column whose distinct values coincidentally fall inside
    # an unrelated unique key is no key by its values alone: the key head leaves it to the Decisions API's closed
    # question (engine/relations.py decide_keys). On six rows of 1 to 3 inside ids 1 to 4 the API holds it a key at
    # 0.75; the two wordings measured that reject it found 6 and 7 fewer of BIRD's held-out keys (DECISIONS.md,
    # 2026-11-30), so the guard is the head's own threshold.
    # A bundle without the key head (engine/data/key_head.json absent) asks the Decisions API about every key.
    from engine.relations import key_head, key_probabilities
    from engine.tables import normalize_tables
    items = {"name": "order_items", "columns": ["item_id", "qty"],
             "rows": [["1", "1"], ["2", "2"], ["3", "3"], ["4", "2"], ["5", "1"], ["6", "3"]]}
    wh = {"name": "warehouse", "columns": ["wh_id", "location"],
          "rows": [["1", "n"], ["2", "s"], ["3", "e"], ["4", "w"]]}
    head = key_head()
    if head is None:
        print("  skip     fk_measure_not_taken_by_values_alone (no key head in this bundle)")
    else:
        held = key_probabilities(normalize_tables([items, wh]))
        measure = held.get(("order_items", "qty", "warehouse", "wh_id"), (0.0,))[0] or 0.0
        if measure >= head.threshold:
            fails.append(f"REG the key head took the measure column qty->warehouse as a key by its values alone "
                         f"(p={measure:.3f})")
        else:
            print("  ok       fk_measure_not_taken_by_values_alone")
    if fails:
        for f in fails:
            print(f"  FAIL {f}")
    return ["unit:" + f.split()[0] for f in fails]


def run_bundle_checks(eng):
    """The knowledgebase-column head and word vectors must load from the bundle baked into THIS image and read a table.

    Serving loads them (engine/kb_columns.py kb_columns) when a request's table is prepared, which needs Postgres; the
    build has none, so this runs the same loader and reads one table: its country column named the country table by
    the head, and each country cell its own word by meaning (nearest, which never asks the API). Every production
    container failed the load of an earlier column head from 2026-09-14 to 2026-09-23 (the head's recorded encoder
    identity included a README.md that never ships) while serving swallowed the error."""
    from engine.kb_columns import kb_columns
    print("\n=== MODEL BUNDLE (knowledgebase columns) ===")
    columns = [("city", ["Paris", "Berlin", "Madrid"]), ("country", ["France", "Germany", "Spain"])]
    try:
        reader = kb_columns()
        named = reader.tables(columns)
        words = reader.nearest(columns[1][1], "country")
    except Exception as exc:  # noqa: BLE001 - a load failure is THE failure this gate reports
        print(f"  FAIL kb_columns_loads: {type(exc).__name__}: {exc}")
        return ["bundle:kb_columns_loads"]
    if named[1][0] != "country" or set(words) != set(columns[1][1]):
        print(f"  FAIL kb_columns_reads: the country column named {named[1]!r}, its cells' words {words!r}")
        return ["bundle:kb_columns_reads"]
    print(f"  ok   kb_columns_loads ({len(reader.types)} types; the city column named {named[0][0]!r}, "
          f"the country column {named[1][0]!r}, {len(words)} of 3 cells their word)")
    return []


def run_offline(eng):
    from regress import offline_cases
    print("\n=== OFFLINE tier (non-world text-to-SQL) ===")
    passed, failed, limits, durations_ms = 0, [], [], []
    for c in offline_cases.CASES:
        started = time.perf_counter()
        try:
            rows, sql = eng.run([dict(t) for t in c["tables"]], c["question"])
            fails = check(c, rows)
        except Exception as e:                               # noqa: BLE001
            rows, sql, fails = None, None, [f"exception: {type(e).__name__}: {e}"]
        durations_ms.append((time.perf_counter() - started) * 1000.0)
        tag = "REG " if c.get("regression") else "    "
        if fails and c.get("known_limitation"):
            # A documented gap in the single typed-AST planner (see the case's note). Reported, not a
            # deploy blocker — the answer is not falsified, the shortfall is tracked in offline_cases.py.
            limits.append(c["name"])
            print(f"  LIMIT    {c['name']}: {c['known_limitation']}")
        elif fails:
            failed.append(c["name"])
            print(f"  FAIL {tag}{c['name']}: {'; '.join(fails)}")
            print(f"            sql={sql}")
        else:
            passed += 1
            print(f"  ok   {tag}{c['name']}")
    print(f"  offline: {passed} passed, {len(failed)} failed"
          + (f", {len(limits)} known-limitation ({', '.join(limits)})" if limits else ""))
    if durations_ms:
        ordered = sorted(durations_ms)
        p50 = ordered[max(0, math.ceil(0.50 * len(ordered)) - 1)]
        p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
        print(f"  offline_case_latency_ms: n={len(ordered)} p50={p50:.1f} "
              f"p95={p95:.1f} max={ordered[-1]:.1f}")
    try:
        import resource
        peak_rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        print(f"  offline_process_peak_rss_mb: {peak_rss_mb:.1f}")
    except (ImportError, AttributeError, OSError):
        print("  offline_process_peak_rss_mb: unavailable on this platform")
    return failed


def run_world(*, include_engine_suites=True):
    if not os.environ.get("KB_PG_PASSWORD"):
        print("\n=== WORLD tier: SKIPPED (no KB_PG_PASSWORD) ===")
        print("  NOTE: a deploy gate MUST run this against a seeded world Postgres (db/sync seed, or a")
        print("        hermetic mini-seed — a documented follow-up, see regress/README.md). Skipped != passed.")
        return [], True
    from regress import world_cases
    print("\n=== WORLD tier (world-model-join, live Postgres) ===")
    return world_cases.run(include_engine_suites=include_engine_suites), False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="offline tier only")
    ap.add_argument("--require-world", action="store_true", help="fail if the world tier is skipped")
    ap.add_argument("--skip-world-subtests", action="store_true",
                    help="run curated world goldens only; execute ENGINE_SUITES separately")
    args = ap.parse_args()

    unit_failed = run_unit_checks()

    eng = Engine()
    off_failed = run_bundle_checks(eng) + run_offline(eng) + unit_failed

    world_failed, skipped = ([], True)
    if not args.offline:
        world_failed, skipped = run_world(include_engine_suites=not args.skip_world_subtests)

    print("\n" + "=" * 60)
    total_fail = len(off_failed) + len(world_failed)
    if total_fail:
        print(f"REGRESSION GATE: FAIL — {total_fail} case(s): {off_failed + world_failed}")
        sys.exit(1)
    if skipped and args.require_world:
        print("REGRESSION GATE: FAIL — world tier required but skipped (no Postgres)")
        sys.exit(1)
    print("REGRESSION GATE: PASS" + ("  (world tier skipped)" if skipped else ""))
    sys.exit(0)


if __name__ == "__main__":
    main()
