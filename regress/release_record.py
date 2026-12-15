"""What a release takes away, against the release before: a script, not a hand list (the fourth outside review,
2026-12-15: a release retired the + Reference suggestions and the nearby-places answers, and deleted three test files
whole, with no record saying so).

    python -m regress.release_record BASE [HEAD] [--log RUN_ALL_LOG]

BASE and HEAD are commits (HEAD omitted: the working tree). It lists:
- the tests deleted: each Python ``test_`` function and each web test file present at BASE and gone at HEAD;
- the assertions removed or changed: each line of a check taken out of a test file and not put back anywhere in the
  diff: an ``assert``, a ``throw new Error``, or a comparison or membership (``==``, ``!=``, `` in ``) inside one (a
  check's arguments over several lines, as tests/test_world.py's ``ok(...)`` calls, which 613664d8 emptied of their
  view checks unrecorded);
- the contract or its checklist changed: each line docs/SHEETS_AS_REASONING.md loses or gains, and each line
  tests/test_datasets.py's ``sheet_contract`` loses or gains (613664d8 amended rule 3 to "no lookup sheet is shown"
  and no record said so);
- each demo dataset's ``prompt.txt`` and ``eval.txt`` line changed, its question and its expectation;
- the capabilities DECISIONS.md says were retired: each line the diff adds there that says something was removed,
  retired or is no longer answered, and each engine file deleted;
- with --log, each test a run_all log skipped, with its reason.

Every release record carries its output (docs/SHEETS_AS_REASONING.md's checklist, P0)."""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_FILES = re.compile(r"^(tests/.+\.py|web/tests/.+\.js)$")
DEMO_FILES = re.compile(r"^web/public/dataset/[^/]+/(prompt|eval)\.txt$")
RETIRED = re.compile(r"\b(retired|removed|deleted|no longer|not answered|are gone|is gone|withdrawn)\b", re.IGNORECASE)
ASSERTION = re.compile(r"^\s*(assert\b|throw new Error\b|assert\.)|==|!=|\bin\b(?!\s*range\b)|\bnot in\b")
COMMENT = re.compile(r"^\s*(#|//|\*)")
CONTRACT_DOC = "docs/SHEETS_AS_REASONING.md"
CONTRACT_CODE, CONTRACT_FUNCTION = "tests/test_datasets.py", "sheet_contract"
SKIP = re.compile(r"^\s*SKIP\s+(\S+?):\s*(.*)$")


def _git(*args: str, root: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def _changed(base: str, head: str | None, root: Path) -> list[tuple[str, str]]:
    """(status, path) of each file the diff from ``base`` to ``head`` (the working tree when None) touches."""
    out = _git("diff", "--name-status", "--no-renames", base, *([head] if head else []), root=root)
    return [(line.split("\t")[0][0], line.split("\t")[-1]) for line in out.splitlines() if line.strip()]


def _text(rev: str | None, path: str, root: Path) -> str:
    """``path`` at ``rev`` (the working tree when None), or "" where it is not."""
    if rev is None:
        file = root / path
        return file.read_text(encoding="utf-8") if file.exists() else ""
    try:
        return _git("show", f"{rev}:{path}", root=root)
    except subprocess.CalledProcessError:
        return ""


def _python_tests(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")}


def _function_lines(source: str, name: str) -> list[str]:
    """The lines of function ``name`` in ``source``, or none."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return source.splitlines()[node.lineno - 1:node.end_lineno]
    return []


def _lost_and_gained(before: list[str], after: list[str], where: str) -> list[str]:
    """Each line ``before`` holds and ``after`` does not ("-") and each the other way ("+"), as ``where: -/+ line``."""
    import difflib

    return [f"{where}: {line[0]} {line[1:].strip()}" for line in difflib.unified_diff(before, after, lineterm="", n=0)
            if line[:1] in "-+" and not line.startswith(("---", "+++")) and line[1:].strip()]


def record(base: str, head: str | None = None, log: str | None = None, root: Path = ROOT) -> dict[str, list[str]]:
    """What the release from ``base`` to ``head`` takes away, by kind."""
    found: dict[str, list[str]] = {"tests deleted": [], "assertions removed or changed": [], "contract or checklist changed": [],
                                   "demo expectations changed": [], "capabilities retired": [], "skips": []}
    changed = _changed(base, head, root)
    diff = _git("diff", "--no-renames", "-U0", base, *([head] if head else []), root=root)
    added = {line[1:].strip() for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")}
    for status, path in changed:
        if TEST_FILES.match(path):
            before, after = _text(base, path, root), _text(head, path, root)
            if path.endswith(".py"):
                found["tests deleted"] += [f"{path}::{name}" for name in sorted(_python_tests(before) - _python_tests(after))]
            elif status == "D":
                found["tests deleted"].append(path)
        if DEMO_FILES.match(path):
            before = [line for line in _text(base, path, root).splitlines() if line.strip() and not line.lstrip().startswith("#")]
            after = [line for line in _text(head, path, root).splitlines() if line.strip() and not line.lstrip().startswith("#")]
            found["demo expectations changed"] += [f"{path}: - {line}" for line in before if line not in after]
            found["demo expectations changed"] += [f"{path}: + {line}" for line in after if line not in before]
        if status == "D" and path.startswith("engine/"):
            found["capabilities retired"].append(f"{path} deleted")
        if path == CONTRACT_DOC:
            found["contract or checklist changed"] += _lost_and_gained(_text(base, path, root).splitlines(), _text(head, path, root).splitlines(), path)
        if path == CONTRACT_CODE:
            found["contract or checklist changed"] += _lost_and_gained(_function_lines(_text(base, path, root), CONTRACT_FUNCTION),
                                                                       _function_lines(_text(head, path, root), CONTRACT_FUNCTION),
                                                                       f"{path}::{CONTRACT_FUNCTION}")
    current = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            current = line.split(" b/", 1)[-1]
        elif line.startswith("-") and not line.startswith("---") and current and TEST_FILES.match(current):
            if ASSERTION.search(line[1:]) and not COMMENT.match(line[1:]) and line[1:].strip() not in added:
                found["assertions removed or changed"].append(f"{current}: {line[1:].strip()}")
        elif line.startswith("+") and not line.startswith("+++") and current == "DECISIONS.md" and RETIRED.search(line):
            found["capabilities retired"].append(f"DECISIONS.md: {line[1:].strip()}")
    if log:
        for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
            match = SKIP.match(line)
            if match:
                found["skips"].append(f"{match.group(1)}: {match.group(2).strip()}")
        found["skips"] = sorted(set(found["skips"]))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("head", nargs="?")
    parser.add_argument("--log", help="a run_all log, for the tests it skipped")
    args = parser.parse_args(argv)
    found = record(args.base, args.head, args.log)
    print(f"# What {args.head or 'the working tree'} takes away against {args.base}\n")
    for kind, items in found.items():
        print(f"## {kind}: {len(items)}")
        for item in items:
            print(f"- {item}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
