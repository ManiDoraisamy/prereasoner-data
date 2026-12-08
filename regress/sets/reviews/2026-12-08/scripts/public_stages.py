"""The stage totals of a public run's engine records (regress.run_public --system prereasoner): right first answers, a
right reading listed, the listing's recall at k, the choice given a right reading listed, the marks' bands, and the
seconds a question took. Totals only: no question, answer or id is printed.
  python public_stages.py <records dir of a run> SET [SET ...]"""
import collections
import json
import os
import statistics
import sys

root, sets = sys.argv[1], sys.argv[2:]
for name in sets:
    rows = [json.loads(line) for line in open(os.path.join(root, name, "engine.jsonl"), encoding="utf-8")]
    n = len(rows)
    right = sum(bool(row.get("engine")) for row in rows)
    listed = sum(any(row.get("listed_right") or []) for row in rows)
    at = {k: sum(any((row.get("listed_right") or [])[:k]) for row in rows) for k in (1, 3, 5, 10, 20, 50)}
    chosen = sum(bool(row.get("engine")) and any(row.get("listed_right") or []) for row in rows)
    bands = collections.defaultdict(lambda: [0, 0])
    for row in rows:
        band = bands[row.get("level") or "no answer"]
        band[0] += 1
        band[1] += bool(row.get("engine"))
    unmarked = sum(count - held for level, (count, held) in bands.items() if level in ("likely_correct", "very_likely_correct", "likely correct", "very likely correct"))
    short = [row for row in rows if (row.get("listed") or 0) <= 35]
    seconds = [row["seconds"] for row in rows if isinstance(row.get("seconds"), (int, float))]
    print(f"{name}: n {n} | right {right} ({100 * right / n:.1f}%) | a right reading listed {listed} ({100 * listed / n:.1f}%), never {n - listed}"
          f" | the choice right given listed {chosen} of {listed} ({100 * chosen / max(listed, 1):.1f}%)")
    print(f"   the listing's recall at k: {at}")
    print("   marks (level: answers, right): " + "; ".join(f"{level}: {count}, {held}" for level, (count, held) in sorted(bands.items())) + f" | unmarked and wrong {unmarked}")
    print(f"   35 or fewer candidates listed: {len(short)} questions, a right reading listed on {sum(any(row.get('listed_right') or []) for row in short)}"
          f" | seconds a question: median {statistics.median(seconds):.1f}, mean {statistics.mean(seconds):.1f}" if seconds else "")
