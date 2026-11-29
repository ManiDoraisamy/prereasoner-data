"""Gather the writers' questions, check each one's shape, run its program again in a sandbox and keep the ones whose
program prints the stated gold.

  written/questions_K.json  ->  candidates.json   (every question with a candidate id, its re-run value and what failed)

A program is run as `python -I -X utf8 <its own file under tools/sandbox> <workbook>` with no network and a timeout; it
is refused unrun when it imports anything but the listed modules or names a call that reaches outside the workbook.
usage: python -X utf8 collect_written.py     (prints counts only)"""
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from regress.eval_sets import fresh_agree  # noqa: E402

SANDBOX = HERE / "sandbox"
ALLOWED = {"pandas", "numpy", "openpyxl", "re", "math", "datetime", "collections", "statistics", "itertools", "json", "sys",
           "functools", "warnings", "decimal", "string", "calendar", "csv", "io"}
FORBIDDEN = re.compile(r"\b(os|subprocess|socket|requests|urllib|http|shutil|pathlib|glob|ctypes|pickle|importlib|builtins|"
                       r"multiprocessing|threading)\b\s*\.|__import__|\beval\s*\(|\bexec\s*\(|\bcompile\s*\(|to_csv|to_excel|"
                       r"to_pickle|to_parquet|\.write\(|https?://|read_html|read_sql|read_pickle|read_parquet|globals\(|"
                       r"locals\(|setattr|delattr")
FIELDS = ("workbook_id", "sheet", "register", "kind", "question", "answer_type", "gold", "program")
KINDS = {"lookup", "count", "sum", "top_n", "comparison", "period", "group", "average"}
TYPES = {"number", "name", "list", "date"}


def static_check(program: str):
    for line in program.splitlines():
        found = re.match(r"\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))", line)
        if found:
            modules = [found.group(1)] if found.group(1) else [part.strip().split()[0] for part in found.group(2).split(",")]
            for module in modules:
                if module.split(".")[0] not in ALLOWED:
                    return f"import {module}"
    found = FORBIDDEN.search(program)
    return f"forbidden: {found.group(0)}" if found else None


def run(candidate_id: str, program: str, workbook: Path):
    bad = static_check(program)
    if bad:
        return None, "static: " + bad
    SANDBOX.mkdir(exist_ok=True)
    script = SANDBOX / (re.sub(r"[^A-Za-z0-9_]+", "_", candidate_id) + ".py")
    script.write_text(program, encoding="utf-8", newline="\n")
    # APPDATA and USERPROFILE only so that a program finds the user's site-packages (site.getusersitepackages)
    env = {key: os.environ[key] for key in ("SystemRoot", "SYSTEMROOT", "WINDIR", "PATH", "APPDATA", "USERPROFILE") if key in os.environ}
    env.update({"TEMP": str(SANDBOX), "TMP": str(SANDBOX), "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                "NO_PROXY": "", "PYTHONIOENCODING": "utf-8", "PYTHONHASHSEED": "0"})
    try:
        done = subprocess.run([sys.executable, "-I", "-X", "utf8", str(script), str(workbook)], cwd=SANDBOX, env=env,
                              capture_output=True, timeout=180, text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return None, "timeout"
    for line in done.stdout.splitlines()[::-1]:
        if "__RESULT__" in line:
            try:
                return json.loads(line.split("__RESULT__", 1)[1]), None
            except ValueError:
                return None, "unreadable result"
    error = (done.stderr or "").strip().splitlines()
    return None, (error[-1] if error else f"exit {done.returncode}")[:300]


def shape(row: dict, sources: dict):
    for field in FIELDS:
        if row.get(field) in (None, ""):
            return f"missing {field}"
    if row["workbook_id"] not in sources:
        return "unknown workbook"
    if row["register"] not in ("plain", "terse"):
        return "register"
    if row["kind"] not in KINDS:
        return "kind"
    if row["answer_type"] not in TYPES:
        return "answer type"
    gold = row["gold"]
    if row["answer_type"] == "number" and (isinstance(gold, bool) or not isinstance(gold, (int, float))):
        return "gold is no number"
    if row["answer_type"] == "list" and not (isinstance(gold, list) and 2 <= len(gold) <= 6 and all(isinstance(v, (str, int, float)) for v in gold)):
        return "gold is no list of 2 to 6"
    if row["answer_type"] == "date" and not (isinstance(gold, str) and re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", gold)):
        return "gold is no ISO date"
    if row["answer_type"] == "name" and not (isinstance(gold, str) and gold.strip()):
        return "gold is no name"
    if re.match(r"\s*(is|are|was|were|does|do|did|has|have|had|can|could|will|would)\b", row["question"], re.I):
        return "reads as a yes/no question"
    return None


def main() -> None:
    sources = {row["id"]: row for row in json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))}
    candidates, failed = [], Counter()
    for path in sorted((ROOT / "written").glob("questions_*.json")):
        rows = json.loads(path.read_text(encoding="utf-8"))
        per_book = Counter()
        for row in rows:
            book = row.get("workbook_id")
            per_book[book] += 1
            entry = {**row, "candidate_id": f"{book}#{per_book[book]}", "writer_file": path.name}
            problem = shape(row, sources)
            if problem is None:
                value, error = run(entry["candidate_id"], row["program"], ROOT / sources[book]["file"])
                entry["rerun"] = value
                if error:
                    problem = "program: " + error
                elif not fresh_agree(row["answer_type"], value, row["gold"]):
                    problem = "program prints another value than the gold"
            entry["problem"] = problem
            failed[problem.split(":")[0] if problem else "kept"] += 1
            candidates.append(entry)
    (ROOT / "candidates.json").write_text(json.dumps(candidates, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    kept = [c for c in candidates if not c["problem"]]
    print("written", len(candidates), "| outcome", dict(failed))
    print("kept by register", dict(Counter(c["register"] for c in kept)), "| by kind", dict(Counter(c["kind"] for c in kept)),
          "| by type", dict(Counter(c["answer_type"] for c in kept)))
    books = Counter(c["workbook_id"] for c in kept)
    print("workbooks with kept questions", len(books), "of", len(sources), "| fewer than 6:", {b: n for b, n in books.items() if n < 6},
          "| none:", sorted(set(sources) - set(books)))


if __name__ == "__main__":
    main()
