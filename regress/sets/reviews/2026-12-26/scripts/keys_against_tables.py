"""keys_against_tables.py [--write]: the DataBench find set's marked answers that were graded wrong, each key beside
what its table says.

The find set (``databench-train``, 400 of DataBench's gold training questions) is read for diagnosis; it is no gate or
test set. The answers are the kept run ``ops-find-final`` (commit a3815cf7, 2026-12-22, the mark formula in place):
29 served with no warning, 4 warned, 9 very likely wrong and owed a retry. Each of the 42 is one of four classes, a
proposal like every verdict of a review (no key, grader or loader changes):

  key            no reading of the question makes the key the table's answer, and the engine's answer is the table's
  tie            more lines hold the value at the cut than the question asks for; the key takes some of them
  two readings   the wording, or two columns of the table, give two answers; the key takes the other
  misread        the engine read the question wrongly

FACTS computes each table's side; CLASSES holds the class. Without --write the record beside this folder
(databench_find_keys.json) is compared with what the tables say now. The count below it is one-sided: only answers
graded wrong were read, so an answer graded right against a wrong key is not counted. A tie the engine answered in
another form than the question asks (038_Stroke/0) is filed under two readings, so it is never counted right."""
import argparse
import ast
import bisect
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from regress import eval_sets
from regress import run_public as public

RECORD = Path(__file__).resolve().parent.parent / "databench_find_keys.json"
RUN, SET = "ops-find-final", "databench-train"
UNMARKED = ("very_likely_correct", "likely_correct")


def by_lines(series, most: int = 3) -> str:
    return ", ".join(f"{value} {count:,}" for value, count in series.value_counts().head(most).items())


def first(frame, order: str, show: str, lines: int, highest: bool) -> list:
    return frame.sort_values(order, ascending=not highest, kind="stable")[show].head(lines).tolist()


def holding(series, value) -> int:
    return int((series == value).sum())


def aircraft(f, key: str) -> str:
    places = ast.literal_eval(key)
    cells = set(f["Incident_Location"].astype(str))
    return (f"Incident_Location by lines: {by_lines(f['Incident_Location'], 7)}; of the key's {len(places)} places, "
            f"{sum(place in cells for place in places)} are cells of the column")


def headlines(f, lines: int):
    return f.assign(length=f["headline"].map(lambda cell: len(str(cell)))).sort_values("length", ascending=False, kind="stable").head(lines)


def roller(f, lines: int, show: str) -> str:
    dated = f.dropna(subset=["opening_date_clean"])
    return (f"by year_introduced, which every line holds: {first(f, 'year_introduced', show, lines, False)}; by opening_date_clean, empty in "
            f"{int(f['opening_date_clean'].isna().sum())} lines: {first(dated, 'opening_date_clean', show, lines, False)}")


FACTS = {
    "db/028_Predict/0": lambda f, key: f"Age reaches {int(f['Age'].max())} in {len(f):,} lines",
    "db/028_Predict/1": lambda f, key: f"DiabetesPedigreeFunction reaches {float(f['DiabetesPedigreeFunction'].max())}",
    "db/028_Predict/16": lambda f, key: (f"the four lines with the most Pregnancies ({first(f, 'Pregnancies', 'Pregnancies', 4, True)}) hold Age "
                                         f"{first(f, 'Pregnancies', 'Age', 4, True)}"),
    "db/028_Predict/18": lambda f, key: f"the five lines with the highest DiabetesPedigreeFunction hold BloodPressure {first(f, 'DiabetesPedigreeFunction', 'BloodPressure', 5, True)}",
    "db/033_Employee/9": lambda f, key: f"Marital_Status by lines: {by_lines(f['Marital_Status'])}",
    "db/033_Employee/11": lambda f, key: f"salary among Work Accident Yes in sales: {by_lines(f[(f['Work Accident'] == 'Yes') & (f['Department'] == 'sales')]['salary'])}",
    "db/045_Predict/5": lambda f, key: f"the average of duration_ms over {len(f):,} lines ({int(f['duration_ms'].isna().sum())} empty) is {float(f['duration_ms'].mean()):.3f}",
    "db/042_Predict/17": lambda f, key: f"G3 among the {holding(f['absences'] > 10, True)} lines with absences above 10, lowest first: {sorted(f[f['absences'] > 10]['G3'].tolist())[:3]}",
    "db/021_Telco/15": lambda f, key: (f"InternetService among MultipleLines Yes: {by_lines(f[f['MultipleLines'] == 'Yes']['InternetService'])}; MultipleLines itself: "
                                       f"{by_lines(f['MultipleLines'])}"),
    "db/049_Boris/12": lambda f, key: f"{int(f['author_id'].nunique())} author_id in {len(f):,} lines: one author, or the author of each of three lines",
    "db/019_Aircraft/13": aircraft,
    "db/029_NYTimes/12": lambda f, key: f"the three longest headlines ({headlines(f, 3)['length'].tolist()} characters) are {headlines(f, 3)['material_type'].tolist()}",
    "db/029_NYTimes/18": lambda f, key: f"the five longest headlines hold {headlines(f, 5)['length'].tolist()} characters",
    "db/031_Trustpilot/10": lambda f, key: (f"{holding(f['country_code'].value_counts(), f['country_code'].value_counts().min())} country codes hold the fewest reviews "
                                            f"({int(f['country_code'].value_counts().min())} each)"),
    "db/047_Bank/17": lambda f, key: f"{holding(f['credit_limit'], f['credit_limit'].max())} customers hold the highest credit_limit, {float(f['credit_limit'].max())}",
    "db/028_Predict/15": lambda f, key: f"{holding(f['BloodPressure'], f['BloodPressure'].min())} lines hold the lowest BloodPressure, {int(f['BloodPressure'].min())}",
    "db/025_Data/12": lambda f, key: (f"{holding(f['Avg. monthly searches'], f['Avg. monthly searches'].max())} of the {len(f)} lines hold the highest Avg. monthly searches, "
                                      f"{int(f['Avg. monthly searches'].max())}"),
    "db/029_NYTimes/15": lambda f, key: f"{holding(f['keywords'].map(len), f['keywords'].map(len).min()):,} articles hold the fewest keywords ({int(f['keywords'].map(len).min())})",
    "db/033_Employee/17": lambda f, key: (f"{holding(f[f['Department'] == 'sales']['Satisfaction Level'], f[f['Department'] == 'sales']['Satisfaction Level'].max())} sales employees hold "
                                          f"the top Satisfaction Level, {float(f[f['Department'] == 'sales']['Satisfaction Level'].max())}"),
    "db/025_Data/5": lambda f, key: f"Ranking runs from {int(f['Ranking'].min())} to {int(f['Ranking'].max())}: the lowest number, or the worst place",
    "db/025_Data/18": lambda f, key: (f"Ranking among the {holding(f['Competition'], 'Low')} Low competition lines: the five lowest numbers "
                                      f"{sorted(f[f['Competition'] == 'Low']['Ranking'].tolist())[:5]}, the five worst places {sorted(f[f['Competition'] == 'Low']['Ranking'].tolist(), reverse=True)[:5]}"),
    "db/001_Forbes/14": lambda f, key: (f"rank runs from {int(f['rank'].min())} (title {f.loc[f['rank'].idxmin(), 'title']}) to {int(f['rank'].max())} "
                                        f"(title {'empty' if pd.isna(f.loc[f['rank'].idxmax(), 'title']) else f.loc[f['rank'].idxmax(), 'title']})"),
    "db/042_Predict/18": lambda f, key: (f"age among the {holding(f['Medu'] > 3, True)} lines with Medu above 3: the four highest {sorted(f[f['Medu'] > 3]['age'].tolist(), reverse=True)[:4]}, "
                                         f"the four most frequent {f[f['Medu'] > 3]['age'].value_counts().head(4).index.tolist()}"),
    "db/045_Predict/16": lambda f, key: (f"popularity: the five highest {sorted(f['popularity'].unique().tolist(), reverse=True)[:5]}, the five most frequent "
                                         f"{f['popularity'].value_counts().head(5).index.tolist()}"),
    "db/035_Billboard/12": lambda f, key: f"{holding(f['Rank'], f['Rank'].min())} songs hold Rank {int(f['Rank'].min())}, over Year {int(f['Year'].min())} to {int(f['Year'].max())}",
    "db/013_Roller/15": lambda f, key: roller(f, 4, "coaster_name"),
    "db/013_Roller/19": lambda f, key: roller(f, 6, "year_introduced"),
    "db/007_Fifa/3": lambda f, key: "taller than 6 feet is read as Height_ft is \"6\"",
    "db/025_Data/0": lambda f, key: "the most visited URL is read as the Keyword with the most lines",
    # warned, or very likely wrong and owed a retry
    "db/025_Data/15": lambda f, key: f"{holding(f['Ranking'], f['Ranking'].min())} lines hold Ranking {int(f['Ranking'].min())}",
    "db/038_Stroke/0": lambda f, key: (f"{holding(f['age'], f['age'].max())} people hold the highest age, {float(f['age'].max())}: stroke "
                                       f"{by_lines(f[f['age'] == f['age'].max()]['stroke'])}; the answer lists them, where yes or no is asked"),
    "db/013_Roller/1": lambda f, key: f"speed_mph reaches {float(f['speed_mph'].max())}; the question is read as one speed column above another",
    "db/013_Roller/12": lambda f, key: "the fastest are read as the highest speed1_value times speed_mph",
    "db/013_Roller/7": lambda f, key: "designed by 'Edwin Madeupname' is read as Designer holds \"coasters\"",
    "db/015_Food/16": lambda f, key: "the names are given, not their lengths",
    "db/015_Food/19": lambda f, key: "the names are counted, not their lengths",
    "db/019_Aircraft/16": lambda f, key: "the highest numbers are read as the longest cells of Onboard_Passengers",
    "db/019_Aircraft/17": lambda f, key: "the highest numbers are read as the longest cells of Onboard_Crew",
    "db/029_NYTimes/11": lambda f, key: (f"material_type among the articles with the fewest keywords: {by_lines(f[f['keywords'].map(len) == f['keywords'].map(len).min()]['material_type'])}; "
                                         "the most common among them is not taken"),
    "db/029_NYTimes/16": lambda f, key: "the headlines are given, not their lengths",
    "db/035_Billboard/0": lambda f, key: "from 1965 is read as the Year of a second line",
    "db/035_Billboard/14": lambda f, key: "the most recent year is not read",
}
CLASSES = {
    **dict.fromkeys(("db/028_Predict/0", "db/028_Predict/1", "db/028_Predict/16", "db/028_Predict/18", "db/033_Employee/9", "db/033_Employee/11",
                     "db/045_Predict/5", "db/042_Predict/17", "db/019_Aircraft/13", "db/029_NYTimes/12", "db/029_NYTimes/18"), "key"),
    **dict.fromkeys(("db/031_Trustpilot/10", "db/047_Bank/17", "db/028_Predict/15", "db/025_Data/12", "db/029_NYTimes/15", "db/033_Employee/17",
                     "db/025_Data/15"), "tie"),
    **dict.fromkeys(("db/025_Data/5", "db/025_Data/18", "db/001_Forbes/14", "db/042_Predict/18", "db/045_Predict/16", "db/035_Billboard/12",
                     "db/013_Roller/15", "db/013_Roller/19", "db/021_Telco/15", "db/049_Boris/12", "db/038_Stroke/0"), "two readings"),
    **dict.fromkeys(("db/007_Fifa/3", "db/025_Data/0", "db/013_Roller/1", "db/013_Roller/12", "db/013_Roller/7", "db/015_Food/16", "db/015_Food/19",
                     "db/019_Aircraft/16", "db/019_Aircraft/17", "db/029_NYTimes/11", "db/029_NYTimes/16", "db/035_Billboard/0", "db/035_Billboard/14"),
                    "misread"),
}


def key_of(item) -> str:
    """The question's key: the truth its grader holds (eval_sets.databench_grader keeps it in the closure)."""
    return str(dict(zip(item.grade.__code__.co_freevars, (cell.cell_contents for cell in item.grade.__closure__)))["truth"])


def table(book: str):
    frame = pd.read_parquet(next(eval_sets._need(eval_sets._databench_root()).glob(book)) / "all.parquet")
    frame.columns = [str(name).split("<")[0] for name in frame.columns]
    return frame


def reviewed() -> list[dict]:
    items = {item.id: item for item in public.items_of(SET, None, 0)[0]}
    rows = public.engine_records(RUN, SET)
    wrong = sorted(key for key, row in rows.items() if row.get("confidence") is not None and not row.get("engine"))
    if set(wrong) != set(CLASSES):
        raise SystemExit(f"the run's marked wrong answers are not the reviewed ones: {sorted(set(wrong) ^ set(CLASSES))}")
    held = []
    for key in wrong:
        row, item = rows[key], items[key]
        held.append({"id": key, "class": CLASSES[key], "level": row["level"], "mark": round(float(row["confidence"]), 4), "question": item.question,
                     "key": key_of(item), "read_as": row.get("read_as"), "answer": row.get("answer"), "table": FACTS[key](table(item.book), key_of(item))})
    return held


def ranked(held: list[tuple[float, bool]]) -> float:
    """The share of (right, wrong) pairs the mark orders rightly, a tie counted half (AUC)."""
    right, wrong = sorted(p for p, r in held if r), sorted(p for p, r in held if not r)
    won = sum(bisect.bisect_left(wrong, p) + 0.5 * (bisect.bisect_right(wrong, p) - bisect.bisect_left(wrong, p)) for p in right)
    return won / (len(right) * len(wrong))


def recount(held: list[dict]) -> None:
    """The run's marked answers by level: as the keys grade them, with the answers the tables themselves give (key, tie)
    counted right, and with the questions that read two ways left out besides."""
    classes = {answer["id"]: answer["class"] for answer in held}
    marked = [row | {"id": key} for key, row in public.engine_records(RUN, SET).items() if row.get("confidence") is not None]
    for name, right_too, left_out in (("as the keys grade", (), ()), ("the tables' own answers right", ("key", "tie"), ()),
                                      ("and the two readings left out", ("key", "tie"), ("two readings",))):
        rows = [(float(row["confidence"]), bool(row.get("engine")) or classes.get(row["id"]) in right_too, row["level"])
                for row in marked if classes.get(row["id"]) not in left_out]
        levels = "; ".join(f"{level.replace('_', ' ')} {sum(r for _p, r, at in rows if at == level)} of {sum(at == level for _p, _r, at in rows)}"
                           for level in ("very_likely_correct", "likely_correct", "likely_wrong", "very_likely_wrong"))
        unmarked = [r for _p, r, at in rows if at in UNMARKED]
        print(f"{name}: {sum(r for _p, r, _l in rows)} right of {len(rows)} marked; no warning {len(unmarked)}, wrong {len(unmarked) - sum(unmarked)} "
              f"({(len(unmarked) - sum(unmarked)) / len(unmarked):.1%}); the mark orders {ranked([(p, r) for p, r, _l in rows]):.3f} of the pairs; right of answers: {levels}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="write the record instead of comparing it")
    args = parser.parse_args()
    held = reviewed()
    record = {"reviewed": "2026-12-26", "run": RUN, "set": SET, "engine_commit": "a3815cf7",
              "what": "the marked answers graded wrong: served with no warning, warned, or very likely wrong and owed a retry", "answers": held}
    if args.write:
        RECORD.write_bytes((json.dumps(record, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
    kept = json.loads(RECORD.read_text(encoding="utf-8"))
    for answer in held:
        print(f"{answer['id'][3:]:20} {answer['class']:13} {answer['level']:20} {answer['question']}\n    key {answer['key'][:150]}\n    table: {answer['table']}")
    for name, levels in (("served with no warning", UNMARKED), ("warned or owed a retry", ("likely_wrong", "very_likely_wrong"))):
        counts = {kind: sum(answer["class"] == kind for answer in held if answer["level"] in levels) for kind in ("key", "tie", "two readings", "misread")}
        print(f"{name}: {sum(counts.values())} answers: {counts}")
    recount(held)
    if kept != record:
        print("the record differs from what the tables say now", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
