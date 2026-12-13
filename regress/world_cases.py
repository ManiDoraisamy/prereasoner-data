"""Knowledgebase tier — the product's differentiator (a sheet's values read as Wikidata's, their attributes joined).

Needs a seeded knowledgebase Postgres (KB_PG_PASSWORD + the knowledgebase schema — the real db/sync seed; a
hermetic mini-seed for fast CI is a documented follow-up, see regress/README.md). Two parts, both gated on Postgres:

  * CURATED goldens run through the LIVE KnowledgeReasoner.serve (the /api/reason entry), the request's links
    reaching each city's country — the canonical customers+orders "total amount in France" = 270 (the README
    flagship) and the France customer count.
  * the existing maintained oracle suites in tests/ (test_world, test_route_wired, test_nongeo) — reused rather
    than re-authored so expectations stay in one place.

Authored, NOT run in the offline dev environment (no Postgres here). Runs where the seed exists.
"""
from __future__ import annotations

import os
import subprocess
import sys

# customers + orders: Ada/Paris + Lin/Lyon are FR (120+150=270); Bo/Berlin is DE. The France filter comes from
# resolving each city -> its country via the world DB, NOT from any column in the upload — the whole point.
CUSTOMERS = {"name": "customers", "columns": ["name", "city"],
             "rows": [["Ada", "Paris"], ["Lin", "Lyon"], ["Bo", "Berlin"]]}
ORDERS = {"name": "orders", "columns": ["customer", "amount"],
          "rows": [["Ada", 120], ["Lin", 150], ["Bo", 200]]}

CURATED = [
    {"name": "world_total_amount_france", "tables": [CUSTOMERS, ORDERS],
     "question": "total amount in France", "expect_scalar": 270,
     "note": "README flagship: the links reach each city's country, then SUM(amount) over French customers = 270."},
    {"name": "world_count_customers_france", "tables": [CUSTOMERS],
     "question": "how many customers in France", "expect_min": 2,
     "note": "the links read Paris+Lyon as France; Berlin as Germany. >=2 (robust to resolution)."},
]

ENGINE_SUITES = ["tests.test_world", "tests.test_route_wired", "tests.test_nongeo"]


def _scalar(res):
    payload = (res or {}).get("result")
    rows = payload.get("rows") or [] if isinstance(payload, dict) else []
    if rows and rows[0]:
        try:
            return int(float(str(rows[0][0]).replace(",", "")))
        except (ValueError, TypeError):
            return rows[0][0]
    return None


def run(*, include_engine_suites=True):
    failed = []
    from engine.knowledge import KnowledgeReasoner
    from regress.live_schema import live_schema, served

    lease = live_schema()
    sub = lease.name
    previous_sub = os.environ.get("AUTH_TEST_SUB")
    os.environ["AUTH_TEST_SUB"] = sub
    try:
        Q = KnowledgeReasoner()
        for c in CURATED:
            try:
                res = served(sub, Q.serve, [dict(t) for t in c["tables"]], c["question"], sub)
                got = _scalar(res)
                ok = (got == c["expect_scalar"]) if "expect_scalar" in c else \
                     (isinstance(got, int) and got >= c["expect_min"])
                diagnostic = ""
                if not ok and isinstance(res, dict):
                    diagnostic = (
                        f" clarify={res.get('clarify')} error={res.get('error')!r}"
                        f" reason={res.get('reason')!r}"
                    )
                print(f"  {'ok  ' if ok else 'FAIL'} {c['name']}: got {got}"
                      f" (want {c.get('expect_scalar', '>=' + str(c.get('expect_min')))})"
                      f"{diagnostic}")
                if not ok:
                    failed.append(c["name"])
            except Exception as e:                           # noqa: BLE001
                print(f"  FAIL {c['name']}: {type(e).__name__}: {e}")
                failed.append(c["name"])
        # Reuse the maintained oracle suites under the same serving-owned schema. A test-only
        # Cloud Build can ask tests.run_all to run the entire ENGINE_SUITES list once instead.
        if include_engine_suites:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            for mod in ENGINE_SUITES:
                rc = subprocess.call([sys.executable, "-m", mod], cwd=root, env=os.environ.copy())
                print(f"  {'ok  ' if rc == 0 else 'FAIL'} {mod} (exit {rc})")
                if rc != 0:
                    failed.append(mod)
    finally:
        if previous_sub is None:
            os.environ.pop("AUTH_TEST_SUB", None)
        else:
            os.environ["AUTH_TEST_SUB"] = previous_sub
        lease.close()
    return failed
