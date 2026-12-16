"""Hermetic tests of the release record (regress/release_record.py): what a release takes away against the release
before, on a throwaway git repository.

Run:  python -m tests.test_release_record
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


def _repo(files: dict[str, str], root: Path) -> str:
    """Commit ``files`` (a path to its text, None to delete it) in ``root``; the commit's id."""
    for path, text in files.items():
        file = root / path
        if text is None:
            file.unlink()
            continue
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c"], cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def test_a_release_record_lists_what_the_release_takes_away() -> None:
    """A deleted test, a removed and a changed assertion, a deleted web test, a changed demo expectation, a retired
    capability and a deleted engine file are each listed; what the release only adds is not."""
    from regress.release_record import record

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        base = _repo({
            "tests/test_a.py": "def test_kept():\n    assert 1 == 1\n    assert 2 == 2\n\n\ndef test_gone():\n    assert True\n",
            "web/tests/near.test.js": "throw new Error('nearby');\n",
            "web/public/dataset/leads/eval.txt": "# a note\ntotal budget in Africa => clarify\ntotal => 5\n",
            "engine/nearby.py": "x = 1\n",
            "DECISIONS.md": "# Decisions\n",
        }, root)
        head = _repo({
            "tests/test_a.py": "def test_kept():\n    assert 1 == 1\n    assert 2 == 3\n\n\ndef test_new():\n    assert 4 == 4\n",
            "web/tests/near.test.js": None,
            "web/public/dataset/leads/eval.txt": "# a new note\ntotal budget in Africa => 0\ntotal => 5\n",
            "engine/nearby.py": None,
            "DECISIONS.md": "# Decisions\n- Nearby places are not answered.\n- A sheet keeps its count.\n",
        }, root)
        found = record(base, head, root=root)
        assert found["tests deleted"] == ["tests/test_a.py::test_gone", "web/tests/near.test.js"], found["tests deleted"]
        removed = found["assertions removed or changed"]
        assert "tests/test_a.py: assert 2 == 2" in removed and "tests/test_a.py: assert True" in removed, removed
        assert "web/tests/near.test.js: throw new Error('nearby');" in removed, removed
        assert not any("1 == 1" in item or "4 == 4" in item for item in removed), removed
        assert found["demo expectations changed"] == ["web/public/dataset/leads/eval.txt: - total budget in Africa => clarify",
                                                      "web/public/dataset/leads/eval.txt: + total budget in Africa => 0"], found["demo expectations changed"]
        assert found["capabilities retired"] == ["engine/nearby.py deleted", "DECISIONS.md: - Nearby places are not answered."], found["capabilities retired"]
        log = root / "run_all.log"
        log.write_text("  PASS  x\n  SKIP test_iana: the runtime bundle is not provisioned\n  SKIP test_iana: the runtime bundle is not provisioned\n", encoding="utf-8")
        assert record(base, head, str(log), root=root)["skips"] == ["test_iana: the runtime bundle is not provisioned"]
        assert all(not items for kind, items in record(head, head, root=root).items()), "a release that changes nothing took something away"
    print("  PASS  a release record lists each test, assertion, expectation and capability the release takes away")


def test_a_release_record_lists_a_check_emptied_over_several_lines_and_a_changed_contract() -> None:
    """The Accuracy review (2026-12-15): 613664d8 took the view checks out of tests/test_world.py's ok(...) calls,
    arguments over several lines that are no assert line, and amended docs/SHEETS_AS_REASONING.md's rule 3 to "no lookup
    sheet is shown"; the record listed neither. Both are listed, a change to sheet_contract too; the two releases that
    took the lookup sheet away are each flagged for it by name."""
    from regress.release_record import ROOT, record

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        base = _repo({
            "tests/test_w.py": 'def test_trail():\n    ok("the lookup",\n       views[0].get("op") == "world_join"\n       and "France" in rows)\n',
            "tests/test_datasets.py": "def sheet_contract(response):\n    broken = []\n    if not response:\n        broken.append('no sheet')\n    return broken\n",
            "docs/SHEETS_AS_REASONING.md": "3. A lookup sheet shows each reached column.\n",
        }, root)
        head = _repo({
            "tests/test_w.py": 'def test_trail():\n    ok("the trail", bool(views))\n',
            "tests/test_datasets.py": "def sheet_contract(response):\n    broken = []\n    return broken\n",
            "docs/SHEETS_AS_REASONING.md": "3. A lookup sheet shows each reached column, and no lookup sheet is shown.\n",
        }, root)
        found = record(base, head, root=root)
        removed = found["assertions removed or changed"]
        assert 'tests/test_w.py: views[0].get("op") == "world_join"' in removed and 'tests/test_w.py: and "France" in rows)' in removed, removed
        contract = found["contract or checklist changed"]
        assert "docs/SHEETS_AS_REASONING.md: + 3. A lookup sheet shows each reached column, and no lookup sheet is shown." in contract, contract
        assert "tests/test_datasets.py::sheet_contract: - broken.append('no sheet')" in contract, contract
    for commit in ("613664d8", "1f4021e5"):
        if subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=ROOT, capture_output=True).returncode:
            print(f"  SKIP  the record of {commit}: this clone does not hold it")
            continue
        listed = [item for items in record(f"{commit}^", commit).values() for item in items]
        assert any("lookup" in item for item in listed), f"{commit}'s record names no lookup sheet"
    print("  PASS  a release record lists a check emptied over several lines and a changed contract; both lookup releases are flagged")


def test_a_release_record_lists_what_a_surviving_test_file_loses() -> None:
    """The fifth outside review (2026-12-15) took out of files that survive: one browser expect(...), one whole browser
    test case, a Sheets add-on assertion, the body of a helper sheet_contract calls; the record listed none of them, only
    a Python comparison. Each is listed now, with a test case turned to test.skip and a Python test left out of TESTS.
    A case that only moves, or a helper only reformatted, is not."""
    from regress.release_record import record

    spec = ("test('matching references reopen',async({page})=>{\n"
            "  await expect(page.locator('.wtab')).toHaveText(['orders','tier','Result']);\n"
            "});\n"
            "test('a deleted link sends nothing',async({page})=>{\n  await expect(page.locator('#chatq')).toHaveValue('');\n});\n"
            "test('a retry settles',async({page})=>{\n  await page.goto('/');\n});\n"
            "test('moved below',async({page})=>{\n  await page.goto('/x');\n});\n")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        base = _repo({
            "web/tests/browser/release-flow.spec.js": spec,
            "sheets-addon/tests/sidebar.test.js": "assert.strictEqual(tabs.length,1);\nconsole.log('ok');\n",
            "tests/test_datasets.py": "def sheet_contract(view):\n    return _recomputed(view)\n\n\ndef _recomputed(view):\n    return recompute(view)\n",
            "tests/test_b.py": "def test_one():\n    assert 1\n\n\ndef test_two():\n    assert 2\n\n\nTESTS = [test_one, test_two]\n",
        }, root)
        lost = spec.replace("  await expect(page.locator('.wtab')).toHaveText(['orders','tier','Result']);\n", "")
        lost = lost.replace("test('a deleted link sends nothing',async({page})=>{\n  await expect(page.locator('#chatq')).toHaveValue('');\n});\n", "")
        lost = lost.replace("test('a retry settles'", "test.skip('a retry settles'")
        lost = lost.replace("test('moved below',async({page})=>{\n  await page.goto('/x');\n});\n", "") + "test('moved below',async({page})=>{\n  await page.goto('/x');\n});\n"
        head = _repo({
            "web/tests/browser/release-flow.spec.js": lost,
            "sheets-addon/tests/sidebar.test.js": "console.log('ok');\n",
            "tests/test_datasets.py": "def sheet_contract(view):\n    return _recomputed(view)\n\n\ndef _recomputed(view):\n    return []\n",
            "tests/test_b.py": "def test_one():\n    assert 1\n\n\ndef test_two():\n    assert 2\n\n\nTESTS = [test_one]\n",
        }, root)
        found = record(base, head, root=root)
        assert found["tests deleted"] == ["tests/test_b.py::test_two (no longer in TESTS)",
                                          "web/tests/browser/release-flow.spec.js::a deleted link sends nothing",
                                          "web/tests/browser/release-flow.spec.js::a retry settles"], found["tests deleted"]
        removed = found["assertions removed or changed"]
        assert "web/tests/browser/release-flow.spec.js: await expect(page.locator('.wtab')).toHaveText(['orders','tier','Result']);" in removed, removed
        assert "sheets-addon/tests/sidebar.test.js: assert.strictEqual(tabs.length,1);" in removed, removed
        assert "tests/test_datasets.py::_recomputed: - return recompute(view)" in found["contract or checklist changed"], found["contract or checklist changed"]
        assert not any("moved below" in item for items in found.values() for item in items), found
    print("  PASS  a release record lists the cases, checks and contract helpers a surviving test file loses")


def test_runner_omissions_and_demo_order_are_visible():
    from regress.release_record import record

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
        demo = "web/public/dataset/customer-orders/eval.txt"
        spec = "web/tests/browser/release-flow.spec.js"
        before = _repo({
            "tests/run_all.py": "SUITES = ['tests.test_a', 'tests.test_b']\nENGINE_SUITES = ['tests.test_geo']\n",
            demo: "Belgium => 8\nchat: next => 10\n",
            spec: "test('a',()=>{\nexpect(x).toBe(5);\n});\nfor(const i of [1,2])test('b'+i,()=>{});\n",
        }, root)
        after = _repo({
            "tests/run_all.py": "SUITES = ['tests.test_a']\nENGINE_SUITES = ['tests.test_geo']\n",
            demo: "chat: next => 10\nBelgium => 8\n",
            spec: "test.only('a',()=>{\n});\nfor(const i of [1])test('b'+i,()=>{});\n",
            "web/tests/other.test.js": "expect(x).toBe(5);\n",
        }, root)
        log = root / "summary.txt"
        log.write_text("  OK    tests.test_a  (exit 0)\n", encoding="utf-8")
        found = record(before, after, str(log), root)
        assert found["suites absent from log"] == ["tests.test_geo"], found
        changes = "\n".join(found["test scheduling changed"])
        assert "test.only" in changes and "tests.test_b" in changes and "[1,2]" in changes
        assert found["assertions removed or changed"] == [f"{spec}: expect(x).toBe(5);"], found
        assert found["demo expectations changed"]
    print("  PASS  omitted suites, focused tests, lost cases, assertion counts and ordered follow-ups")


TESTS = [test_runner_omissions_and_demo_order_are_visible,
         test_a_release_record_lists_what_the_release_takes_away,
         test_a_release_record_lists_a_check_emptied_over_several_lines_and_a_changed_contract,
         test_a_release_record_lists_what_a_surviving_test_file_loses]


def main() -> int:
    failed = []
    for test in TESTS:
        try:
            test()
        except Exception as exc:  # noqa: BLE001 - a test runner reports every failure
            failed.append(test.__name__)
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nrelease record: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
