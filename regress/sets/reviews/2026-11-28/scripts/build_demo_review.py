"""The demo gate's review record: every shipped expectation beside an independent answer and a proposed verdict.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/build_demo_review.py [OUT_DIR]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import csv
import json

HERE = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
out.mkdir(parents=True, exist_ok=True)
rows = json.loads((HERE / "demo" / "comparison.json").read_text(encoding="utf-8"))

# (dataset, n) -> (verdict, reason)
VERDICTS = {
    ("formesign-hospital-transfers", 0): ("Expectation wrong",
        "The file's four United States hospitals report 14 + 11 + 9 + 12 = 46 transfers. The expectation, 32, leaves out Mayo Clinic's 14 because the knowledgebase holds no hospital of that name: it is what the engine can reach, not what the file says."),
    ("neartail-orders", 5): ("Accept both scales", "The expectation is the fraction 0.6232; a person asked for a share says 62.3%. A grader that takes 0.6232 and refuses 62.32 tests the engine's form, not its answer."),
    ("neartail-orders", 7): ("Accept both scales", "\"What percentage\": the expectation is 0.3, the percentage is 30."),
    ("formfacade-leads", 3): ("Expectation right", "No lead is from Africa. The expectation (say so, no number) and the reviewer's 0 with \"no row matches\" are one finding."),
    ("formfacade-leads", 4): ("Expectation right; the tolerance cannot test it",
        "The line exists to check that the earlier request for US dollars survives a wider scope. The unconverted 62,000 is 13.96% from the expectation, inside the 15% tolerance: on the number alone, failing to convert passes."),
    ("customer-orders", 1): ("Expectation right; the gate's second pass asks it out of context",
        "After the prompt (a total) the shorthand means Europe's total in pounds, as expected. The gate's existing-conversation pass asks it in a conversation that ended on an average, where the product's own rule keeps the average: the one miss every gate reports is the procedure's, not the product's and not the expectation's."),
    ("customer-orders", 10): ("Expectation right", "Every order converted and averaged; averaging the dollar orders alone (876) drops 15 of 23 orders."),
    ("orders-tiers", 1): ("Expectation right", "The tier's discount applies to the tier's customers; min_order_amount says how a customer earns the tier."),
    ("orders-tiers", 2): ("Expectation right", "The shorthand keeps France from the turn before."),
    ("formfacade-leads", 6): ("Expectation right", "Both end days are inside \"between August 4 and August 9\"."),
    ("formesign-hospital-transfers", 3): ("Expectation right", "Each line states a hospital's number of transfers; the question asks for transfers. The engine reaches 8 through a wrong match: the knowledgebase's row for this cell is Toronto East General Hospital, another hospital of the same country."),
}

lines = []
for r in rows:
    verdict, reason = VERDICTS.get((r["dataset"], r["n"]), ("Expectation right", ""))
    if r["fx"] and (r["dataset"], r["n"]) not in VERDICTS:
        verdict = "Expectation right; stored at an older rate"
    lines.append({"Dataset": r["dataset"], "Turn": r["n"], "Chat shorthand": "yes" if r["chat"] else "", "Verdict (proposed)": verdict, "Owner's verdict": "",
                  "Expected": json.dumps(r["expected"], ensure_ascii=False) if not isinstance(r["expected"], (int, float)) else r["expected"],
                  "Independent answer": json.dumps(r["reviewer"], ensure_ascii=False) if not isinstance(r["reviewer"], (int, float, str)) else r["reviewer"],
                  "Agree": "yes" if r["agree"] else "no", "Currency expectation": "yes" if r["fx"] else "",
                  "Distance from the answer at the rates of 2026-11-18": r["note"].replace("fx off ", "") if r["fx"] else "",
                  "Totals before conversion": json.dumps(r["native"], ensure_ascii=False) if r["native"] else "",
                  "Reason": reason or (r["ambiguity"] or ""), "Question": r["question"], "Read as (shorthand)": r["resolved"] or ""})
with open(out / "demo_gate_review.csv", "w", encoding="utf-8-sig", newline="") as sink:
    writer = csv.DictWriter(sink, fieldnames=list(lines[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
counts = {}
for line in lines:
    counts[line["Verdict (proposed)"]] = counts.get(line["Verdict (proposed)"], 0) + 1
print(len(lines), counts)
(out / "demo_gate_review.json").write_text(json.dumps({
    "dataset": "the demo gate: web/public/dataset/*/prompt.txt and eval.txt, tests/test_datasets.py EXPECTED (24 datasets, 24 prompts and 81 follow-ups)",
    "status": "proposed 2026-11-28; the owner confirms or overrides each verdict. No expectation is changed.",
    "method": "Two reviewers (Claude Fable 5.2), each given half the datasets' data files, the questions in order and the ECB rates of 2026-11-18 (regress/sets/demo_maps), and no expectation, answered every turn with their own code; places from their own geography. Compared with the shipped expectations: a number within one cent, a currency figure by its distance from the expectation.",
    "compared": len(lines), "agree": sum(line["Agree"] == "yes" for line in lines), "verdicts": counts,
    "currency_expectations": {"count": sum(1 for r in rows if r["fx"]), "tolerance": 0.15,
                              "stored_values_from_the_answer_at_2026_11_18_rates": "0.45% to 5.45% (customer-orders and customers-orders expect 365.63 and 374.23 for the same 322 euros: computed on different days)",
                              "an_answer_with_no_conversion_falls_inside_the_tolerance_for": ["total in France in US dollars (970 against 1126.66, 13.9%)", "Europe in pounds (2102 against 1917.48, 9.6%)", "Belgium in US dollars (322 against 365.63, 11.9%)", "leads: all of Europe in US dollars (62000 against 72056.40, 14.0%)"],
                              "what_still_catches_it": "tests/test_datasets.py grade_answer and regress/browser_gold.py also require the response's typed currency record (converted or identity); the dev replay's demo_grade (regress/run_dev_decisions.py) checks the number alone."},
}, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
