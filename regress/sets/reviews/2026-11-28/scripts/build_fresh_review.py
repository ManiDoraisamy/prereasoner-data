"""Fresh dev's review record: every question's key beside an independent answer, a proposed verdict, and the engine's
figures re-scored against the proposal. Writes review.csv and review.json to OUT.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_fresh_review.py [OUT_DIR]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import csv
import gzip
import hashlib
import json
import subprocess

from regress import eval_sets

HERE = Path(__file__).resolve().parents[1]
ROOT = Path("regress/sets/fresh_dev")
out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
out.mkdir(parents=True, exist_ok=True)

# id -> (verdict, also accepted, reason). Every other question: "Key right".
VERDICTS = {
    "FD-0040": ("Key text wrong", [["California", "Florida", "New York"]],
                "The key's \"California5\" is the sheet's cell with its footnote mark 5; the state is California. Accept the name without the mark."),
    "FD-0058": ("Accept both", [20],
                "21 distinct values of Cause of Death, one of them the line \"All causes\", which is no cause: 20 is as good an answer."),
    "FD-0077": ("Accept both", [200928],
                "The statewide line prints 200,975; the 117 hospital lines add to 200,928. \"Across all hospitals combined\" allows either."),
    "FD-0173": ("Accept both", [0.6973764490543014],
                "The cell stores the fraction 0.69738 and shows 70%; the key holds it as 69.738. The same answer at either scale."),
    "FD-0112": ("Key right; accept the sheet's label", ["From state sources [H]"],
                "The sheet names the column \"From state sources [H]\"; the key writes \"State sources\". An answer in the sheet's own words is right."),
    "FD-0188": ("Key right; grader rejects a right form", ["Sep-23"],
                "The sheet's column for September 2023 is headed \"Sep-23\"; the grader reads that text as 23 September of this year and rejects it."),
    "FD-0039": ("Key right", [], "Ten cells hold an exact zero (shown as a dash); Texas holds 39 enrollees shown as 0. Counting Texas (11) misreads the sheet's own note."),
    "FD-0043": ("Key right", [], "\"Other foodborne gastroenteritis\" is the unspecified remainder, not a pathogen; a top three holding it is the weaker reading."),
    "FD-0049": ("Key right", [], "The sheet prints 81; 557 of 691 is 80.6, a figure the question does not ask to compute."),
    "FD-0050": ("Key right", [], "38 lines are Critical Access; that 5 of them reported nothing does not change their class."),
    "FD-0067": ("Key right", [], "2018 (59.1) is inside \"between 1909 and 2018\" as people use it."),
    "FD-0089": ("Key right", [], "The sheet prints the ratio as 81."),
    "FD-0100": ("Key right; weak question", [], "2025 leads only because it has 53 weeks of 38 conditions; by cases the year is 2021. Counting report lines is the plainer reading of \"weekly disease reports\"."),
    "FD-0104": ("Key right", [], "The question names the reporting time period, which is the Time Period column."),
    "FD-0120": ("Key right", [], "2019 is inside \"between 2015 and 2019\"."),
    "FD-0121": ("Key right", [], "The question asks about citizens: the citizen-based column."),
    "FD-0122": ("Key right", [], "The question asks about citizen registration: the citizen-based column."),
    "FD-0124": ("Key right", [], "The question asks about the citizen population: the citizen-based column."),
    "FD-0148": ("Key right", [], "The two categories tie at 1,612; the grader ignores order."),
    "FD-0151": ("Key right", [], "The sheet prints ten division lines, Pacific as two of them; the key ranks the lines the sheet prints."),
    "FD-0180": ("Key right; weak question", [], "No line reports a zero; the two territories with no count print a dot. The answer is 0."),
    "FD-0192": ("Key right", [], "The sheet holds FIPS codes and no state names."),
    "FD-0195": ("Key right", [], "The sheet's own column is \"Air Carrier Fatalities\"; adding air taxi and commuter flights (170 months) is the weaker reading."),
}

# Yes/no answers of the engine that match the key while their reading (the answer's read-as line, in engine_sidebar.json
# and engine_yesno.json: the Sheets sidebar's payload at 5309cbd9) is not the question's comparison. FD-0059 is not one:
# its reading is roundabout but keeps the lines where the rate is above 1,000, the question's own threshold.
ACCIDENTAL = {
    "FD-0016": "compares a sum across unrelated columns with the donor count; female and male donors are never compared",
    "FD-0052": "compares a total with itself over the lines where the rate is at least 0.9, on a column of whole percents: Yes whatever the rate",
    "FD-0076": "compares the Child Core Set's count with the number 2023, not with the Adult Core Set's count",
    "FD-0092": "compares the payments with the number 2024, not with one billion",
    "FD-0099": "tests whether the cases equal the number 2020",
    "FD-0111": "compares two figures of Texas; California is never read (marked very likely wrong and retried)",
    "FD-0190": "compares with the number 1978, not with zero",
}

left_out = {Path(n).name for n in json.loads((ROOT / "work" / "same_publication_as_frozen.json").read_text(encoding="utf-8"))["files"]}
questions = [row for row in map(json.loads, (ROOT / "questions.jsonl").read_text(encoding="utf-8").splitlines()) if Path(row["workbook_file"]).name not in left_out]
review = {r["id"]: r for r in json.loads((HERE / "fresh" / "comparison.json").read_text(encoding="utf-8"))}
engine = {}
for way in ("whole", "sidebar"):
    path = HERE / f"engine_{way}.json"
    engine[way] = {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))} if path.exists() else {}


yes_no_path = HERE / "engine_yesno.json"
yes_no = {r["id"]: r for r in json.loads(yes_no_path.read_text(encoding="utf-8"))} if yes_no_path.exists() else {}


def shown(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def accepted(row, answer) -> bool:
    """The key, or a form the proposal also accepts."""
    if eval_sets.fresh_agree(row["answer_type"], answer, row["gold"]):
        return True
    return any(eval_sets.fresh_agree("name" if isinstance(also, str) and row["answer_type"] == "date" else row["answer_type"], answer, also)
               for also in VERDICTS.get(row["id"], ("", [], ""))[1])


def engine_answer(record, answer_type):
    """What the grader reads of the engine's answer, and of its retry where one was served."""
    if not record or record.get("error"):
        return None, None
    first = eval_sets.fresh_answer([tuple(r) for r in record.get("rows") or []], answer_type)
    retry = record.get("retry") or {}
    second = eval_sets.fresh_answer([tuple(r) for r in retry.get("rows") or []], answer_type) if retry.get("rows") else None
    return first, second


lines, rescored = [], {way: {"replayed": 0, "first_right_by_key": 0, "first_right_by_proposal": 0, "changed": []} for way in engine}
for row in questions:
    qid = f"fd/{row['id']}"
    seen = review[qid]
    verdict, also, reason = VERDICTS.get(row["id"], ("Key right", [], ""))
    line = {"ID": row["id"], "Verdict (proposed)": verdict, "Owner's verdict": "", "Key": shown(row["gold"]), "Independent answer": shown(seen["reviewer"]),
            "Agree": "yes" if seen["agree"] else "no", "Also accept (proposed)": "; ".join(shown(a) for a in also), "Reason": reason or (seen["ambiguity"] or ""),
            "Question": row["question"], "Answer type": row["answer_type"], "Kind": row["kind"], "Workbook": row["workbook_file"], "Sheet": row.get("sheet") or ""}
    for way, records in engine.items():
        record = records.get(qid)
        first, second = engine_answer(record, row["answer_type"])
        line[f"Engine, {way}: first answer"] = "" if record is None else shown(first)
        if record is not None and not record.get("error"):
            by_key, by_proposal = bool(record.get("right")), accepted(row, first)
            tally = rescored[way]
            tally["replayed"] += 1
            tally["first_right_by_key"] += by_key
            tally["first_right_by_proposal"] += by_proposal
            if by_key != by_proposal:
                tally["changed"].append(row["id"])
            line[f"Engine, {way}: right by the key / by the proposal"] = f"{'yes' if by_key else 'no'} / {'yes' if by_proposal else 'no'}"
            if second is not None:
                line[f"Engine, {way}: first answer"] += f" | retry: {shown(second)} ({'right' if accepted(row, second) else 'wrong'} by the proposal)"
        else:
            line[f"Engine, {way}: right by the key / by the proposal"] = ""
    line["Engine, sidebar: the right word by accident"] = ACCIDENTAL.get(row["id"], "")
    lines.append(line)

# The as-served records keep no answer rows. A replayed first answer stands for the served one only where the served
# record shows the same reading and no retry took its place; the other misses stay as the key graded them.
RECORDS_AT = "ec71528c"      # the commit whose as-served records this review re-scores (run on the code of 5309cbd9)
as_served = {}
by_id = {f"fd/{row['id']}": row for row in questions}
for way, name in (("whole", "served"), ("sidebar", "served_upload_sidebar")):
    blob = subprocess.run(["git", "show", f"{RECORDS_AT}:regress/sets/dev_decisions/{name}/freshdev.jsonl.gz"], capture_output=True, check=True).stdout
    records = [json.loads(line) for line in gzip.decompress(blob).decode("utf-8").splitlines() if line.strip()]
    tally = {"questions": len(records), "right_by_key": sum(r["final_right"] for r in records), "became_right": [], "misses_not_rescored": 0}
    for r in records:
        if r["final_right"]:
            continue
        replayed = engine[way].get(r["id"])
        # ... and the replayed answer is itself wrong by the key: a miss the later code already answers is that code's gain
        same = (replayed is not None and not replayed.get("error") and not r["retried"] and not replayed.get("right")
                and str(replayed.get("read_as") or "")[:280] == str(r["read_as"])[:280])
        if same and accepted(by_id[r["id"]], engine_answer(replayed, by_id[r["id"]]["answer_type"])[0]):
            tally["became_right"].append(r["id"][3:])
        elif not same:
            tally["misses_not_rescored"] += 1
    tally["right_by_proposal"] = tally["right_by_key"] + len(tally["became_right"])
    as_served[way] = tally

with open(out / "fresh_dev_review.csv", "w", encoding="utf-8-sig", newline="") as sink:
    writer = csv.DictWriter(sink, fieldnames=list(lines[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
verdict_counts = {}
for line in lines:
    verdict_counts[line["Verdict (proposed)"]] = verdict_counts.get(line["Verdict (proposed)"], 0) + 1
record = {
    "dataset": "fresh-dev (regress/sets/fresh_dev/questions.jsonl, the 176 questions the dev set uses)",
    "questions_sha256": hashlib.sha256((ROOT / "questions.jsonl").read_bytes()).hexdigest(),
    "status": "proposed 2026-11-28; the owner confirms or overrides each verdict. questions.jsonl and the loader are unchanged.",
    "method": "Eight reviewers (Claude Fable 5.2), each given a share of the workbooks, the questions and their answer types and nothing else, answered every question from the cells with their own code and named any second defensible reading. Their answers were compared with the key by the set's grader (regress/eval_sets.py fresh_agree); every disagreement and every second reading was then judged against the sheet. The engine's own answers are the dev replay's, on the recorded API answers, at commit 5309cbd9.",
    "reviewed": len(lines), "independent_answer_agrees_with_key": sum(line["Agree"] == "yes" for line in lines),
    "verdicts": verdict_counts,
    "proposals": {qid: {"verdict": v[0], "also_accept": v[1], "reason": v[2]} for qid, v in VERDICTS.items() if v[1]},
    "engine_first_answers_rescored": rescored,
    "yes_no_answers": {"questions": sum(row["answer_type"] == "yes_no" for row in questions),
                       "engine_first_answers_right_by_the_key_on_the_sidebar_payload": sum(1 for row in questions if row["answer_type"] == "yes_no" and ((engine["sidebar"].get(f"fd/{row['id']}") or yes_no.get(f"fd/{row['id']}") or {}).get("right"))),
                       "of_them_the_right_word_by_accident": ACCIDENTAL,
                       "note": "A yes/no key is matched half the time by any answer. The grader cannot tell these from right answers; the read-as line can."},
    "engine_as_served_rescored": {"records_at_commit": RECORDS_AT, **as_served},
}
(out / "fresh_dev_review.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
print(json.dumps({k: v for k, v in record.items() if k not in ("method", "proposals")}, ensure_ascii=False, indent=1))
