"""run_all.py — run the full Prereasoner test suite and report a single pass/fail.

Runs each suite as a subprocess and aggregates exit codes. Suites self-skip when their infra isn't
present, so this is safe to run anywhere:
  - test_mcp            always runs (in-process stub; no external deps)
  - test_orchestrator   runs iff Gemini is configured (GOOGLE_CLOUD_PROJECT, application-default
                        credentials; else SKIP, exit 0)
  - test_world/geo/...  run iff KB_PG_PASSWORD is set (else SKIP, exit 0) — the real engine tests

The PRE-DEPLOY gate is `regress.run_regression` (offline text-to-SQL goldens + world-model-join goldens);
its world tier reuses these engine suites. cloudbuild.yaml runs the offline tier in the built image; run
this (or `regress.run_regression --require-world`) against a seeded Postgres for the full world suite.

Run:  python -m tests.run_all
Env:  RUN_ENGINE_TESTS=0 skips the live-Postgres engine suites even if KB_PG_PASSWORD is set.
      RUN_ORCHESTRATOR_TESTS=0 skips the live Gemini orchestrator suite.
"""
from __future__ import annotations

import os
import subprocess
import sys

import engine.config  # noqa: F401 — autoloads repo .env so KB_PG_PASSWORD/GOOGLE_CLOUD_PROJECT reach the
# spawned suites; without it the world suites silently SKIP (or return 1) and the gate falsely looks green.

SUITES = ["tests.test_sheet_compile", "tests.test_program", "tests.test_factory", "tests.test_numeric_storage", "tests.test_suggestions", "tests.test_answer", "tests.test_connected", "tests.test_messy_benchmark", "tests.test_keep_gate", "tests.test_sidebar_read", "tests.test_sql_ast", "tests.test_query_contract", "tests.test_llm", "tests.test_calculations", "tests.test_analysis", "tests.test_deterministic_emitters", "tests.test_decomposition", "tests.test_complex_datasets", "tests.test_routing", "tests.test_kb_columns", "tests.test_typed_columns", "tests.test_key_calibration", "tests.test_mark",
          "tests.test_compose", "tests.test_converse", "tests.test_master_ingest",
          "tests.test_enrichment", "tests.test_source_sync", "tests.test_app_migrations",
          "tests.test_request_limits", "tests.test_request_timing", "tests.test_request_database",
          "tests.test_dimension_model", "tests.test_concurrent_requests",
          "tests.test_kb_memo", "tests.test_encode_cache", "tests.test_stream_buffer",
          "tests.test_dataset_semantics", "tests.test_dataset_gold",
          "tests.test_conversations", "tests.test_sheet_sessions", "tests.test_provenance",
          "tests.test_release", "tests.test_promotion_gate", "tests.test_community_deploy",
          "tests.test_mcp", "tests.test_orchestrator_unit", "tests.test_openai_api", "tests.test_orchestrator"]
# Whole suites of the Decisions path's model-backed code (engine/named, the stock reading): the engine image installs the
# model stack, the public CI's hermetic job does not; there they are skipped, as skipped, never counted as passes.
TORCH_SUITES = {"tests.test_answer", "tests.test_connected", "tests.test_kb_columns", "tests.test_sidebar_read"}
ENGINE_SUITES = ["tests.test_world", "tests.test_nongeo", "tests.test_world_joins",
                 "tests.test_route_wired", "tests.test_geo",
                 "tests.test_datasets", "tests.test_question_families", "tests.test_scale", "tests.test_request_replay_live",
                 "tests.test_pg_deadline_live"]


# The suites that read the live knowledgebase or the live models: every other suite runs hermetic (tests/__init__.py).
LIVE_SUITES = {*ENGINE_SUITES, "tests.test_orchestrator"}


def suite_timeout_seconds(module):
    """Bound every suite while allowing full CPU/model-backed dataset replays."""
    override = os.environ.get("TEST_SUITE_TIMEOUT_SECONDS")
    default = 7200 if module in ENGINE_SUITES or module == "tests.test_complex_datasets" else 900
    seconds = int(override) if override is not None else default
    if seconds <= 0:
        raise ValueError("TEST_SUITE_TIMEOUT_SECONDS must be positive")
    return seconds


def main():
    if os.environ.get("LIVE_ENGINE_ONLY", "0") == "1":
        suites = list(ENGINE_SUITES)
    else:
        suites = list(SUITES)
        if os.environ.get("RUN_ORCHESTRATOR_TESTS", "1") == "0":
            suites.remove("tests.test_orchestrator")
        if os.environ.get("RUN_ENGINE_TESTS", "1") != "0":
            suites += ENGINE_SUITES

    import importlib.util

    results, skipped = [], []
    for mod in suites:
        if mod in TORCH_SUITES and importlib.util.find_spec("torch") is None:
            print(f"\n{'='*70}\n# {mod}\n{'='*70}\nSKIP  {mod}: needs torch (the engine image installs it)", flush=True)
            skipped.append(mod)
            continue
        suite_timeout = suite_timeout_seconds(mod)
        print(f"\n{'='*70}\n# {mod}\n{'='*70}", flush=True)
        # A hermetic suite reads the bge-m3 vectors and the Decisions answers it needs from their record (tests/recorded.py,
        # tests/__init__.py): the public CI's job has no model stack and no key. A live suite reads and asks as serving does.
        env = dict(os.environ) if mod in LIVE_SUITES else {**os.environ, "PREREASONER_HERMETIC": "1"}
        try:
            completed = subprocess.run(
                [sys.executable, "-m", mod],
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                timeout=suite_timeout,
                env=env,
            )
            rc = completed.returncode
        except subprocess.TimeoutExpired:
            print(f"TIMEOUT  {mod} exceeded {suite_timeout}s", flush=True)
            rc = 124
        results.append((mod, rc))

    print(f"\n{'='*70}\n# SUMMARY\n{'='*70}")
    failed = [m for m, rc in results if rc != 0]
    for mod, rc in results:
        print(f"  {'OK  ' if rc == 0 else 'FAIL'}  {mod}  (exit {rc})")
    for mod in skipped:
        print(f"  SKIP  {mod}  (needs torch)")
    if failed:
        print(f"\n{len(failed)} suite(s) FAILED: {', '.join(failed)}")
        sys.exit(1)
    print("\nAll invoked suites exited successfully. Inspect SKIP messages above: "
          "skipped tests are NOT passes, and omitted live/orchestrator suites were not run.")
    sys.exit(0)


if __name__ == "__main__":
    main()
