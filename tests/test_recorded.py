"""The hermetic record (tests/recorded.py Decisions) recorded from several threads at once, as a request asks its closed
questions (engine/program/answer.py decisions_read): every line whole, each body once. On 2026-12-15 a record made from
empty held a line beginning mid-answer, two threads' appends written at one offset, and every suite after it failed to
read the record."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests import recorded


def _whole(line: str) -> bool:
    try:
        return isinstance(json.loads(line), dict)
    except ValueError:
        return False


def test_bodies_recorded_from_many_threads_are_each_one_whole_line():
    bodies = [json.dumps({"questions": {"q": {"criteria": {"a": "a"}}}, "n": n}).encode("utf-8") for n in range(800)]
    first, second = bodies[:400], bodies[400:]

    def live(payload: bytes) -> dict:
        time.sleep(0.001)
        n = json.loads(payload)["n"]
        pad = "x" * (40 + n % 13)                                     # lines of unequal length, as the API's are
        return {"answers": {f"q{i}": {"choice": "a", "probabilities": {"a": 1.0}, "pad": pad} for i in range(60)},
                "tokens": n}

    with tempfile.TemporaryDirectory() as folder:
        saved = (recorded.FOLDER, recorded.DECISIONS, os.environ.get(recorded.RECORDING))
        recorded.FOLDER, recorded.DECISIONS = Path(folder), Path(folder) / "decisions.jsonl"
        os.environ[recorded.RECORDING] = "1"
        try:
            transport = recorded.Decisions()
            transport.live = live
            with ThreadPoolExecutor(max_workers=16) as pool:          # distinct bodies
                answers = list(pool.map(transport, first))
            lines = recorded.DECISIONS.read_text(encoding="utf-8").splitlines()
            torn = [n for n, line in enumerate(lines) if not _whole(line)]
            with ThreadPoolExecutor(max_workers=16) as pool:          # each new body asked by two threads
                list(pool.map(transport, second + second[::-1]))
            lines = recorded.DECISIONS.read_text(encoding="utf-8").splitlines()
            reread = recorded.Decisions()
        finally:
            recorded.FOLDER, recorded.DECISIONS = saved[0], saved[1]
            if saved[2] is None:
                os.environ.pop(recorded.RECORDING, None)
            else:
                os.environ[recorded.RECORDING] = saved[2]
    assert not torn, f"{len(torn)} of 400 lines not whole, the first at line {torn[0] + 1}"
    assert [a["tokens"] for a in answers] == list(range(400))
    assert all(_whole(line) for line in lines), f"{sum(not _whole(line) for line in lines)} lines not whole"
    tokens = sorted(json.loads(line)["tokens"] for line in lines)
    assert tokens == list(range(800)), f"{len(tokens)} lines for 800 bodies"
    assert len(reread.answers) == 800

TESTS = [
    test_bodies_recorded_from_many_threads_are_each_one_whole_line,
]

if __name__ == "__main__":
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"  ok    {test.__name__}")
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_recorded: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
