"""levels_off_dev.py --dev REPLAY [REPLAY ...] --judge READ: the mark's four levels on the workbooks the rules were
written from beside the workbooks no rule was written from, on this project's own questions.

Fresh dev's third and fourth rounds were each split by workbook before use (regress/sets/fresh_dev/manifest.json,
regress/sets/fresh_judge/manifest.json): the find halves are read for development (302 questions on 52 workbooks, from
the third round's first id on), the judge halves never (296 questions on 52 workbooks). One pipeline made both, so the
halves differ in whether a rule, or the mark's fit, has seen them.

  --dev     the folder of a dev replay's records (regress/results/dev_decisions/TAG, its freshdev.jsonl); several
            folders give several columns (each workbook whole; as the Sheets sidebar sends it, --upload sidebar)
  --judge   the folder of a served read of the judge half (regress/results/frozen/TAG, its progress.jsonl): the keep
            gate's own read. It is counted, never shown: no question, key, answer or id of it is printed

Each column: the questions, the first answers right, those served with no warning and how many of them are wrong, each
level's answers and how many are right, how many of the wrong first answers were warned of or retried, and how well
the four levels alone order right above wrong (AUC, a level's answers tied). Then the last --dev column against the
judge column: by Fisher's exact test over the questions, and, because a workbook's questions fail together, by
resampling each side's workbooks (10,000 draws, a fixed seed). Counts alone, and nothing is fitted."""
import argparse
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from regress import eval_sets
from regress import run_dev_decisions as dev

LEVELS = ("very_likely_correct", "likely_correct", "likely_wrong", "very_likely_wrong")
OPEN = LEVELS[:2]


def records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def find_halves(folder: Path) -> list[tuple]:
    """(level, right, workbook) of each fresh dev question of the third and fourth rounds in a dev replay's records."""
    manifest = json.loads((eval_sets.SETS / "fresh_dev" / "manifest.json").read_text(encoding="utf-8"))
    first = int(manifest["third_round"]["first_id"].split("-")[1])
    books = {item.id: item.book for item in eval_sets.fresh_dev()}
    rows = [row for row in records(folder / "freshdev.jsonl") if int(row["id"].split("FD-")[1]) >= first]
    return [(row.get("level"), dev.pick_right(row), books[row["id"]]) for row in rows]


def judge_halves(folder: Path) -> list[tuple]:
    """(level, right, workbook) of each question of a served read of the judge half: its first answer, before any
    retry. The workbook is held to resample by and is never printed."""
    books = {item.id: item.book for item in eval_sets.fresh_judge()}
    return [(row.get("level"), bool(row["first_right"]), books[row["id"]]) for row in records(folder / "progress.jsonl")]


def wilson(wrong: int, of: int) -> str:
    if not of:
        return "none"
    share, z = wrong / of, 1.96
    centre = (share + z * z / (2 * of)) / (1 + z * z / of)
    half = z * math.sqrt(share * (1 - share) / of + z * z / (4 * of * of)) / (1 + z * z / of)
    return f"{wrong} of {of} ({share:.1%}, 95% {centre - half:.1%} to {centre + half:.1%})"


def fisher(a: tuple, b: tuple) -> float:
    """Two-sided exact test that (wrong, of) is one share in both columns."""
    (x, n), (y, m) = a, b
    total, wrong = n + m, x + y

    def chance(k: int) -> float:
        return math.comb(wrong, k) * math.comb(total - wrong, n - k) / math.comb(total, n)

    seen = chance(x)
    return sum(chance(k) for k in range(max(0, n - (total - wrong)), min(n, wrong) + 1) if chance(k) <= seen * (1 + 1e-9))


SHARES = {"first answer wrong": lambda level, right: (not right, True),
          "no warning and wrong": lambda level, right: (level in OPEN and not right, level in OPEN),
          "likely correct and wrong": lambda level, right: (level == "likely_correct" and not right, level == "likely_correct")}


def resampled(answers: list[tuple], draws: int, seed: int) -> dict:
    """Each share of SHARES over ``draws`` resamples of the answers' workbooks, with replacement."""
    books = sorted({book for _, _, book in answers})
    tallies = {key: {book: [0, 0] for book in books} for key in SHARES}
    for level, right, book in answers:
        for key, share in SHARES.items():
            wrong, of = share(level, right)
            tallies[key][book][0] += wrong
            tallies[key][book][1] += of
    chooser = random.Random(seed)
    shares = {key: [] for key in SHARES}
    for _ in range(draws):
        drawn = chooser.choices(books, k=len(books))
        for key in SHARES:
            wrong, of = sum(tallies[key][book][0] for book in drawn), sum(tallies[key][book][1] for book in drawn)
            shares[key].append(wrong / of if of else 0.0)
    return shares


def counted(answers: list[tuple]) -> dict:
    answers = [(level, right) for level, right, _ in answers]
    by = {level: [sum(1 for held, _ in answers if held == level), sum(right for held, right in answers if held == level)] for level in LEVELS}
    marked = sum(n for n, _ in by.values())
    right = sum(r for _, r in by.values())
    wrong = marked - right
    ordered = sum(by[level][1] * sum(by[lower][0] - by[lower][1] for lower in LEVELS[at + 1:]) + 0.5 * by[level][1] * (by[level][0] - by[level][1])
                  for at, level in enumerate(LEVELS))
    served = sum(by[level][0] for level in OPEN)
    unwarned = served - sum(by[level][1] for level in OPEN)
    return {"questions": len(answers), "carry a mark": marked, "first answer right": sum(right for _, right in answers),
            "first answer wrong": (len(answers) - sum(right for _, right in answers), len(answers)),
            "served with no warning": served, "no warning and wrong": (unwarned, served),
            **{level.replace("_", " "): f"{by[level][1]} of {by[level][0]}" for level in LEVELS},
            "likely correct and wrong": (by["likely_correct"][0] - by["likely_correct"][1], by["likely_correct"][0]),
            "wrong, warned of or retried": f"{wrong - unwarned} of {wrong}",
            "the levels order right above wrong": f"{ordered / (right * wrong):.3f}" if right and wrong else "none"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", type=Path, nargs="+", required=True, help="a dev replay's folder; several give several columns")
    parser.add_argument("--judge", type=Path, required=True, help="the folder of a served read of the judge half")
    args = parser.parse_args()
    sides = [(f"find halves, {folder.name}", find_halves(folder)) for folder in args.dev]
    sides.append((f"never-read halves, {args.judge.name}", judge_halves(args.judge)))
    columns = [(name, counted(answers)) for name, answers in sides]
    for name, _ in columns:
        print(name)
    for key in columns[0][1]:
        cells = [wilson(*column[key]) if isinstance(column[key], tuple) else str(column[key]) for _, column in columns]
        print(f"{key:36s} | " + " | ".join(f"{cell:>40s}" for cell in cells))
    (_, last), (_, judge) = columns[-2], columns[-1]
    for key in ("first answer wrong", "no warning and wrong", "likely correct and wrong"):
        print(f"{key}, the last find column against the never-read halves: Fisher's exact test, two-sided, p = {fisher(last[key], judge[key]):.2g}")
    draws = 10000
    here, there = resampled(sides[-2][1], draws, 20261226), resampled(sides[-1][1], draws, 20261227)
    print(f"by workbook ({len({book for _, _, book in sides[-2][1]})} and {len({book for _, _, book in sides[-1][1]})} workbooks, {draws} resamples of each side's):")
    for key in SHARES:
        apart = sorted(b - a for a, b in zip(here[key], there[key]))
        print(f"  {key}, the never-read halves less the last find column: median {apart[draws // 2]:+.1%}, 95% from {apart[int(draws * 0.025)]:+.1%} to "
              f"{apart[int(draws * 0.975)]:+.1%}; above zero in {sum(gap > 0 for gap in apart) / draws:.1%} of the resamples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
