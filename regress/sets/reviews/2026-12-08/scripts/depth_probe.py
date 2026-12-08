"""The depth probe's report. The dev questions with no right reading among the 50 candidates listed at the reference
were replayed with the decoder listing and the verifier running 600 (a scratch worktree at 6157aa1d with
engine/program/answer.py DECODE_K = 600; never on main; the choice still reads the first 50). Where the first candidate
that returns the right answer now stands, and the place that answer would take in a listing of one line an answer.
  python depth_probe.py <the reference replay's records dir> <the probe's records dir> [-v]"""
import collections
import json
import os
import sys

reference, probe = sys.argv[1], sys.argv[2]
total = collections.Counter()
for name in ("wtq", "databench", "messy", "freshdev"):
    path = os.path.join(probe, name + ".jsonl")
    if not os.path.exists(path):
        print(name, "no record")
        continue
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    found, places, sizes, distinct = [], [], [], []
    for row in rows:
        rights, answers = row.get("listed_right") or [], row.get("listed_answer") or []
        sizes.append(len(rights))
        distinct.append(len(set(answers)))
        at = next((i for i, right in enumerate(rights) if right), None)
        if at is not None:
            found.append((at, row["id"]))
            places.append(len(set(answers[:at])))
    bands = collections.Counter("under 50" if at < 50 else "50 to 99" if at < 100 else "100 to 199" if at < 200 else "200 to 399" if at < 400 else "400 on"
                                for at, _ in found)
    n = len(rows)
    print(f"{name:10} replayed {n:3d} | a right-answer candidate within 600: {len(found):3d} | its place: {dict(sorted(bands.items()))} | "
          f"candidates that run, mean {sum(sizes) / max(1, n):.0f}; distinct answers, mean {sum(distinct) / max(1, n):.0f}")
    if places:
        print(f"{'':10} listed one line an answer, the right answer stands within the first 50 on {sum(place < 50 for place in places)} of {len(places)}"
              f" (median place {sorted(places)[len(places) // 2]})")
    total["replayed"] += n
    total["found"] += len(found)
    if "-v" in sys.argv:
        for at, key in sorted(found):
            print("     ", key, "first right at", at)
print("total", dict(total))
