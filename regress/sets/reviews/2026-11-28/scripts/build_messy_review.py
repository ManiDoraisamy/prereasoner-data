"""Messy dev's review record: every key beside an independent answer and the other readings it named, a proposed
verdict, the forms the proposal also accepts (each computed here from the workbook's rows, never from the engine), and
the engine's figures re-scored against the proposal. Writes messy_dev_review.csv and .json to OUT.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_messy_review.py [OUT_DIR]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import csv
import gzip
import json
import subprocess

from regress import messy_cases as mc
from regress.messy_workbooks import workbook

HERE = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
out.mkdir(parents=True, exist_ok=True)
number, equals = mc.number, mc.equals


def distinct(sheet, column, test):
    return len({r[column] for r in sheet.select(test)})


def proposals() -> dict:
    """question -> (verdict, [expected tuples also accepted], reason)."""
    found = {}
    # --- roster: a present-tense question about the workforce, on a sheet that keeps the people who left
    s = mc.Sheet(workbook("roster")[0])
    employed, active = (lambda r: r["Status"] in ("A", "L")), (lambda r: r["Status"] == "A")
    why = "The roster keeps the people who left (Status T, with a Term Dt); the key counts them. \"{}\" asks about the people here now: still employed (A or L), or active (A)."
    for question, test in (("how many part timers do we have", equals("FT/PT", "PT")), ("how many women work here", equals("Gender", "F")),
                           ("how many people in marketing", equals("Dept", "Mktg")), ("how many in the london office", equals("Loc", "LON")),
                           ("how many work from home", equals("Loc", "remote")), ("how many people have a perfect review", equals("Rating", "5")),
                           ("how many full timers in bangalore", lambda r: r["FT/PT"] == "FT" and r["Loc"] == "BLR")):
        found[question] = ("Accept three readings", [("scalar", [s.count(lambda r, t=test: t(r) and employed(r)), s.count(lambda r, t=test: t(r) and active(r))])], why.format(question))
    eng, fin = equals("Dept", "Eng"), equals("Dept", "Fin")
    found["avg pay in engineering"] = ("Accept three readings", [("scalar", [s.mean("Base Sal", lambda r: eng(r) and employed(r)), s.mean("Base Sal", lambda r: eng(r) and active(r))])], why.format("avg pay in engineering"))
    found["what do we pay the finance folks in total"] = ("Accept three readings", [("scalar", [s.total("Base Sal", lambda r: fin(r) and employed(r)), s.total("Base Sal", lambda r: fin(r) and active(r))])], why.format("what do we pay"))
    found["average incentive"] = ("Accept three readings", [("scalar", [s.mean("Bonus %", employed), s.mean("Bonus %", active)])], why.format("average incentive"))
    found["headcount by office"] = ("Accept three readings", [("groups", s.by("Loc", test=employed)), ("groups", s.by("Loc", test=active))], why.format("headcount"))
    # --- people or lines: the key takes both for "how many people cancelled" and "how many flunked", lines alone here
    why = "The key counts lines; \"{}\" can as well mean people. The key itself takes both counts for \"how many people cancelled\" and \"how many flunked\"."
    s = mc.Sheet(workbook("orders")[0])
    found["how many people opted in to our emails"] = ("Accept both", [("scalar", distinct(s, "Email", equals("Accepts Marketing", "yes")))], why.format("how many people opted in"))
    found["how many used a promo"] = ("Accept both", [("scalar", distinct(s, "Email", lambda r: r["Discount Code"] != ""))], why.format("how many used a promo"))
    found["what's our aov"] = ("Accept both", [("scalar", s.mean("Total", equals("Financial Status", "paid")))],
                               "The key averages every order's Total, refunded, voided and pending ones among them; the average over paid orders is the figure a shop reports as often.")
    s = mc.Sheet(workbook("appointments")[0])
    found["first time visitors"] = ("Accept both", [("scalar", distinct(s, "Patient", equals("New Patient", "TRUE")))], why.format("first time visitors"))
    found["how many returning patients"] = ("Accept both", [("scalar", distinct(s, "Patient", equals("New Patient", "FALSE")))], why.format("how many returning patients"))
    s = mc.Sheet(workbook("marks")[0])
    found["how many skipped the exam"] = ("Accept both", [("scalar", distinct(s, "Roll No", equals("Result", "Absent")))], why.format("how many skipped"))
    found["how many scored above 90"] = ("Accept both", [("scalar", distinct(s, "Roll No", lambda r: (number(r["Marks"]) or 0) > 90))], why.format("how many scored above 90"))
    totals = {}
    for r in s.rows:
        totals[(r["Roll No"], r["Student"])] = totals.get((r["Roll No"], r["Student"]), 0.0) + (number(r["Marks"]) or 0.0)
    best = max(totals.values())
    found["who topped"] = ("Accept both", [("first", sorted(name for (_, name), total in totals.items() if total == best))],
                           "The key names anyone with one mark of 100 (14 students). On a marksheet of 12 exams a student, the one who topped is the student with the highest total.")
    # --- what is still open or current
    s = mc.Sheet(workbook("deals")[0])
    open_deal = lambda r: not r["Stage"].startswith("Closed")  # noqa: E731
    found["pipeline by rep"] = ("Accept both", [("groups", s.by("Deal Owner", "Amount", test=open_deal))],
                                "The key adds every deal, won and lost ones too. A pipeline is the deals still open; that reading is the better one.")
    found["how many deals are likely to close, over 75 percent"] = ("Accept both", [("scalar", s.count(lambda r: number(r["Probability (%)"]) > 75 and open_deal(r)))],
                                                                    "The key counts the 329 deals already won (probability 100). \"Likely to close\" is said of deals still open.")
    s = mc.Sheet(workbook("inventory")[0])
    kept = lambda r: str(r["Discontinued"]).strip().upper() not in ("Y", "YES", "TRUE", "1")  # noqa: E731
    found["how many items need reordering"] = ("Accept both", [("scalar", s.count(lambda r: number(r["QOH"]) <= number(r["ROP"]) and kept(r)))],
                                               "The key counts discontinued items below their reorder point; a discontinued item is not reordered.")
    found["most expensive thing for us to buy"] = ("Accept both", [("first", s.labels_at("Description", "Unit Cost", kept) + s.labels_at("SKU", "Unit Cost", kept))],
                                                   "The key's item is discontinued; the costliest item still bought is as good an answer.")
    tables = workbook("subscriptions")
    s = mc.Sheet(tables[0])
    flagged = equals("Cancel At Period End", "TRUE")
    found["how many will drop off at the end of their billing cycle"] = ("Key wrong: accept instead", [("scalar", [s.count(lambda r: flagged(r) and r["Status"] == "active"), s.count(lambda r: flagged(r) and r["Status"] in ("active", "past_due", "unpaid"))])],
                                                                         "The key counts every line with the flag, and 4,309 of its 4,821 are already canceled. \"Will drop off\" is said of subscriptions still running; the reviewer would not accept the key's count.")
    insured = mc.Sheet(workbook("appointments")[0]).by("Insurance", test=lambda r: r["Insurance"] != "None")
    found["which payer covers the most visits"] = ("Key too generous: accept instead", [("first", sorted(k for k, v in insured.items() if v == max(insured.values())))],
                                                   "The key also takes \"None\", the visits with no insurer: the largest group and not a payer. The reviewer would not accept it.")
    key_first = next(c.expected[1] for c in mc.cases(["subscriptions"]) if c.question == "who is our biggest customer by spend")
    emails = sorted({r["Customer Email"] for r in s.rows if r["Customer ID"] in key_first})
    found["who is our biggest customer by spend"] = ("Key right; accept the customer's e-mail", [("first", emails)],
                                                     "The key names the customer by Customer ID; an answer naming the same customer by Customer Email is right.")
    sheets = [mc.Sheet(t) for t in workbook("keywords")]
    searches = [number(r["Avg. monthly searches"]) for sheet in sheets for r in sheet.rows if number(r["Avg. monthly searches"]) is not None]
    found["avg searches across everything"] = ("Accept both", [("scalar", sum(searches) / len(searches))],
                                               "The key averages the first tab; \"across everything\" in a workbook of four keyword tabs laid out alike is as well all four.")
    s = sheets[0]
    high_comp = equals("Competition", "High")
    low, high = s.mean("Top of page bid (low range)", high_comp), s.mean("Top of page bid (high range)", high_comp)
    found["average cpc for high competition terms"] = ("Accept three readings", [("scalar", [low, (low + high) / 2])],
                                                       "The sheet has no cost-per-click column, only a low and a high top-of-page bid. The key takes the high one; the low one and the midpoint are no worse.")
    s = mc.Sheet(workbook("expenses")[0])
    found["electricity and internet bills"] = ("Accept both", [("groups", s.by("Vendor", "Amt", test=equals("Category", "Utilities")))],
                                               "The key adds the two bills into one figure; an answer giving each bill its own total (the electricity vendor, the internet vendor) answers the same question.")
    s = mc.Sheet(workbook("roster")[0])
    in_money = lambda test=None: (lambda rows: sum(number(r["Base Sal"]) * number(r["Bonus %"]) / 100 for r in rows) / len(rows))(s.select(test))  # noqa: E731
    verdict, also, reason = found["average incentive"]
    found["average incentive"] = (verdict, also + [("scalar", [in_money(), in_money(lambda r: r["Status"] in ("A", "L"))])],
                                  reason + " The sheet holds the incentive as Bonus %, a share of Base Sal: the same average in money is a reading too.")
    found["churn by year"] = ("Key right; the grader cannot read a right answer", [],
                              "The key's labels are years. The grader takes a row's label from its first cell that is not a number, so a row of a year and a count has no label: no answer can be graded right.")
    return found


def year_rows_right(expected, rows) -> bool:
    """The grader's fix this record proposes: a breakdown whose key labels are numbers is read by each row's first cell."""
    kind, gold = expected
    if kind != "groups" or not all(number(k) is not None for k in gold):
        return False
    seen = {}
    for row in rows:
        if len(row) >= 2 and number(row[0]) is not None:
            seen[str(int(number(row[0])))] = [number(v) for v in row[1:] if number(v) is not None]
    return all(k in seen and any(mc._close(x, v) for x in seen[k]) for k, v in gold.items())


def right(expected, rows) -> bool:
    return bool(rows) and mc.grade(expected, {"result": {"columns": [], "rows": rows}})[0] == "right"


def right_by_proposal(case, verdict, also, rows) -> bool:
    """Right by the key or by a form the proposal also accepts; by the proposal's forms alone where it replaces the key."""
    if "accept instead" in verdict:
        return bool(rows) and any(right(e, rows) for e in also)
    return bool(rows) and (right(case.expected, rows) or year_rows_right(case.expected, rows) or any(right(e, rows) for e in also))


def short(value, limit=160):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit - 1] + "…"


found = proposals()
comparison = {r["id"]: r for r in json.loads((HERE / "messy" / "comparison.json").read_text(encoding="utf-8"))}
RECORDS_AT = "ec71528c"      # the commit whose as-served records this review re-scores (run on the code of 5309cbd9)
served = {}
for way, name in (("whole", "served"), ("upload", "served_upload_web")):
    blob = subprocess.run(["git", "show", f"{RECORDS_AT}:regress/sets/dev_decisions/{name}/messy.jsonl.gz"], capture_output=True, check=True).stdout
    served[way] = {r["id"]: r for r in map(json.loads, gzip.decompress(blob).decode("utf-8").splitlines())}
engine = {}
for way in ("whole", "upload"):
    engine[way] = {}
    for path in (HERE / f"engine_messy_{way}.json", HERE / f"engine_messy_{way}_more.json"):     # the misses; the keys the proposal replaces
        if path.exists():
            engine[way].update({r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))})

lines, tallies = [], {way: {"right_by_key": 0, "right_by_proposal": 0, "became_right": [], "became_wrong": [], "misses_not_rescored": []} for way in served}
for at, case in enumerate(mc.cases()):
    if case.split != "dev":
        continue
    qid = f"messy{at}"
    seen = comparison[qid]
    verdict, also, reason = found.get(case.question, ("Key right", [], ""))
    others = "; ".join(f"{short(a['reading'], 110)} -> {short(a['answer'], 50)}" for a in seen["alternatives"] if not a["right"])
    line = {"ID": qid, "Workbook": case.workbook, "Verdict (proposed)": verdict, "Owner's verdict": "", "Question": case.question, "Key": seen["key"],
            "Independent answer": short(seen["reviewer"], 200), "Independent reading": short(seen["reading"], 260),
            "Key against the independent answer": seen["class"],
            "Also accept (proposed; in place of the key where the verdict says instead)": "; ".join(f"{k}: {short(g if not isinstance(g, dict) else {str(a): b for a, b in g.items()}, 200)}" for k, g in also),
            "Reason": reason, "Other readings the reviewer named (not proposed)": short(others, 600)}
    for way in served:
        record, replayed = served[way].get(qid), engine[way].get(qid)
        by_key = bool(record and record["final_right"])
        by_proposal = by_key
        answer = ""
        if replayed and not replayed.get("error"):
            answer = short((replayed.get("rows") or [])[:3], 200)
            # the served record keeps no rows: the replayed answer stands for the served one only where it is the same
            # reading, no retry took its place, and the replayed answer is itself wrong by the key (a miss the later
            # code already answers is that code's gain, not the proposal's)
            same_reading = record is not None and not record["retried"] and str(replayed.get("read_as") or "")[:280] == str(record["read_as"])[:280]
            if not by_key and same_reading and not replayed.get("right"):
                by_proposal = right_by_proposal(case, verdict, also, replayed.get("rows") or [])
            elif not by_key:
                tallies[way]["misses_not_rescored"].append(qid)
            elif "accept instead" in verdict and same_reading and replayed.get("right"):
                # a key the proposal replaces: an answer the key took is right only if the proposal's forms take it
                by_proposal = right_by_proposal(case, verdict, also, replayed.get("rows") or [])
        elif not by_key:
            tallies[way]["misses_not_rescored"].append(qid)
        tallies[way]["right_by_key"] += by_key
        tallies[way]["right_by_proposal"] += by_proposal
        if by_proposal and not by_key:
            tallies[way]["became_right"].append(qid)
        if by_key and not by_proposal:
            tallies[way]["became_wrong"].append(qid)
        line[f"Engine as served, {way}: right by the key / by the proposal"] = f"{'yes' if by_key else 'no'} / {'yes' if by_proposal else 'no'}"
        line[f"Engine, {way}: answer (misses replayed)"] = answer
    lines.append(line)

with open(out / "messy_dev_review.csv", "w", encoding="utf-8-sig", newline="") as sink:
    writer = csv.DictWriter(sink, fieldnames=list(lines[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
verdicts, classes = {}, {}
for line in lines:
    verdicts[line["Verdict (proposed)"]] = verdicts.get(line["Verdict (proposed)"], 0) + 1
    classes[line["Key against the independent answer"]] = classes.get(line["Key against the independent answer"], 0) + 1
roster_strict = [line["ID"] for line in lines if line["Verdict (proposed)"] == "Accept three readings" and line["Workbook"] == "roster"]
record = {
    "dataset": "the messy benchmark's dev split (regress/messy_cases.py, 120 questions on 10 seeded workbooks)",
    "status": "proposed 2026-11-28; the owner confirms or overrides each verdict. regress/messy_cases.py is unchanged.",
    "method": "Two reviewers (Claude Fable 5.2), each given half the workbooks as CSV files and the questions, and no key, answered every question with their own code and named every other reading they would not call a colleague wrong for. Their answers and each named reading were graded against the key by the set's own grader. Each form this record proposes to accept is computed here from the workbook's rows.",
    "reviewed": len(lines), "key_against_the_independent_answer": classes, "verdicts": verdicts,
    "grader": {"tolerance": "0.5% of the key on every scalar: 48 count-like keys of 200 or more accept a count off by one or more (213 takes 212 and 214; 7,630 takes 7,592 to 7,668).",
               "any_cell": "A one-row answer is right if any number in it is the key; a list of as many rows as a count is right; a list of n rows is right whatever the rows hold.",
               "year_labels": "A breakdown whose labels are numbers (messy14, churn by year) can never be graded right."},
    "roster_questions_that_turn_on_the_owner's_ruling": roster_strict,
    "engine_as_served_rescored": tallies,
}
(out / "messy_dev_review.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
print(json.dumps({k: v for k, v in record.items() if k != "method"}, ensure_ascii=False, indent=1))
