"""The new engine reads no word of any language from its own code: no regular expression holds a word, no month or weekday
is spelled, no stop list or word ending is kept. Meaning comes from the learned readers (owner's rule, 2026-11-12: "you
can't have a single word in English anywhere in the code or config file to lookup"). This scans the serving packages'
source and the training packages that make its data (experiment snapshots under data/ excepted), so a word list cannot
come back unnoticed.

A month or a weekday is spelled where it is data: a text of three words or fewer that holds one, or one that holds four or
more. The text of an option names one as an example ("this weekend: the Saturday and Sunday of the week today stands in"):
the Decisions API reads it beside the question, and nothing is looked up in it.

Allowed, and named here with the reason: the program language's own identifiers (names.py files and the factory's
grammar: what a coordinate or an operator is called, never compared with a question or a cell); the spreadsheet file
format's own codes (Excel's error values and number-format tokens), which the file stores the same in every language;
the names the engine gives its own tables and columns on a request's database (store.py: "_t0_rates", "c3_day"); one public
source's URL layout; and the factory's privacy screen, which decides what is never sent to an external model,
not what anything means.
usage: python -m tests.test_no_word_lookups"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("engine/program", "engine/named", "engine/sheet", "training/factory")
# what the docstring allows: the file format's own codes, the engine's own table names, the program grammar, a source's URL layout, the privacy screen
FORMAT_GRAMMAR = {
    ("engine/sheet/values.py", r"^#(?:NULL!|DIV/0!|VALUE!|REF!|NAME\?|NUM!|N/A|ERROR!|GETTING_DATA)$"),
    ("engine/sheet/grid.py", None),
    ("engine/program/store.py", None),
    ("training/factory/grammar.py", None),
    ("training/factory/public.py", r"edgar/data/(\d+)/(\d{10}-\d{2}-\d{6})\.txt"),
    ("training/factory/screen.py", None),
}
_REGEX_CALLS = {"compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split"}
_WORD_IN_PATTERN = re.compile(r"[A-Za-z]{3,}")
_MONTHS_AND_DAYS = re.compile(r"\b(?:january|february|march|april|june|july|august|september|october|november|december|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
_FORBIDDEN_NAMES = ("_STOP", "STOP_WORDS", "stem", "SHORTHAND", "_MONTHS", "TOTAL_WORD", "_LEXICON")


def _pattern_words(pattern: str) -> list[str]:
    """Letters in a pattern that are words, not regex syntax: escapes (\\d, \\w, \\b), named groups, inline flags and
    character classes are cut first."""
    text = re.sub(r"\\[A-Za-z]", "", pattern)
    text = re.sub(r"\(\?P<\w+>", "(", text)
    text = re.sub(r"\(\?P=\w+\)", "", text)
    text = re.sub(r"\(\?[aiLmsux-]+\)", "", text)
    text = re.sub(r"\[(?:\\.|[^\]])*\]", "", text)
    return _WORD_IN_PATTERN.findall(text)


def _sources():
    for package in PACKAGES:
        for path in sorted((ROOT / package).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if "/data/" not in relative:
                yield relative, path.read_text(encoding="utf-8")


def _allowed(path: str, pattern: str) -> bool:
    return any(path == allowed and (allowed_pattern is None or pattern == allowed_pattern) for allowed, allowed_pattern in FORMAT_GRAMMAR)


def _prose(tree: ast.AST) -> set[int]:
    """The strings of a module that are statements of their own, as a docstring is: no code reads them."""
    return {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}


def worded_patterns(path: str, text: str) -> list[str]:
    """The regular expressions of a source that hold a word."""
    found = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "re" and node.func.attr in _REGEX_CALLS and node.args:
            first = node.args[0]
            pattern = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
            if pattern is None and isinstance(first, ast.JoinedStr):
                pattern = "".join(v.value for v in first.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if pattern and _pattern_words(pattern) and not _allowed(path, pattern):
                found.append(f"{path}:{node.lineno} {pattern[:80]!r} holds {_pattern_words(pattern)[:4]}")
    return found


def spelled_dates(path: str, text: str) -> list[str]:
    """The texts of a source that spell a month or a weekday as data."""
    tree = ast.parse(text)
    prose, found = _prose(tree), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            held = {name.lower() for name in _MONTHS_AND_DAYS.findall(node.value)}
            if held and (len(node.value.split()) <= 3 or len(held) >= 4):
                found.append(f"{path}:{node.lineno} {node.value[:60]!r}")
    return found


def word_tables(path: str, text: str) -> list[str]:
    """The stop lists, word endings and word tables a source defines or calls, by the names they went by."""
    tree = ast.parse(text)
    named = [(node, node.name) for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
    named += [(node, target.id) for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
              for target in (node.targets if isinstance(node, ast.Assign) else [node.target]) if isinstance(target, ast.Name)]
    named += [(node, node.func.id if isinstance(node.func, ast.Name) else node.func.attr) for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))]
    return [f"{path}:{node.lineno} {name}" for node, name in named if name in _FORBIDDEN_NAMES]


def _everywhere(finder) -> list[str]:
    return [line for path, text in _sources() for line in finder(path, text)]


def test_no_regular_expression_holds_a_word() -> None:
    found = _everywhere(worded_patterns)
    assert not found, "a regular expression holds a word:\n" + "\n".join(found)


def test_no_month_or_weekday_is_spelled() -> None:
    found = _everywhere(spelled_dates)
    assert not found, "a month or a weekday is spelled in code:\n" + "\n".join(found)


def test_no_stop_list_stemming_or_word_table_comes_back() -> None:
    found = _everywhere(word_tables)
    assert not found, "a word list or a word ending rule is back:\n" + "\n".join(found)


def test_each_finder_tells_what_is_forbidden_from_what_is_not() -> None:
    """A guard nothing can fail guards nothing: each finder is tried on a source that breaks the rule and on one that keeps it."""
    broken = {
        worded_patterns: ('re.search(r"\\bhow many\\b", question)', 're.compile(rf"^(?:total|sum) {name}$")'),
        spelled_dates: ('NAMES = ("January", "February")', 'DAY = {"on Monday": 1}', 'ALL = "january february march april"'),
        word_tables: ("_STOP = {'the', 'a'}", "def stem(word):\n    return word", "root = language.stem(word)", "SHORTHAND: dict = {}"),
    }
    kept = {
        worded_patterns: ('re.sub(r"\\s+", " ", text)', 're.compile(r"(?P<amount>\\d+)")', 'text = "how many"'),
        spelled_dates: ('def f():\n    """In March."""', 'OPTION = "a day of the week before today: last Friday, since Monday"'),
        word_tables: ('def f(base, step, shared):\n    stem = f"{base}_{step}"\n    shared.add(stem)',),
    }
    for finder, sources in broken.items():
        for source in sources:
            assert finder("engine/program/x.py", source), (finder.__name__, "passed", source)
    for finder, sources in kept.items():
        for source in sources:
            assert not finder("engine/program/x.py", source), (finder.__name__, "refused", source)


def main() -> int:
    tests = [(name, item) for name, item in globals().items() if name.startswith("test_") and callable(item)]
    failed = 0
    for name, item in tests:
        try:
            item()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
    print(f"{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
