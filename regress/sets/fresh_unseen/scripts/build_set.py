"""Write the set's folder from the selected questions: workbooks/, questions.jsonl, manifest.json, verification.json,
review.csv and verify.html, with the record of how every candidate was written and checked under work/ and the tools
that made it under scripts/.

The scripts ran in the folder that made the set (candidates.json, written/, verified/ and the rest beside tools/), which
work/ keeps; copied here, they record how the set was made.
usage: python -X utf8 build_set.py TARGET_FOLDER     (prints counts only; refuses a folder that already holds questions.jsonl)"""
import csv
import hashlib
import html
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "fresh-unseen-20261129"
DATE = "2026-11-29"
LICENSE = ("Published by a U.S. federal agency on its own site. A work of the United States Government is not subject to "
           "copyright in the United States (17 U.S.C. 105).")
TOOLS = ("writer_brief.md", "verifier_brief.md", "vet.py", "collect_written.py", "make_verify_groups.py", "compare_verified.py",
         "select_questions.py", "build_set.py", "rerun_set.py")


# built from parts, so that the copy of this script under scripts/ names no machine either and is left as written
USER_SITE = str(Path.home() / "AppData" / "Roaming" / "Python" / "Python314" / "site-packages")
USER_SITE_LINE = 'sys.path.append(r"' + USER_SITE + '")'
REPO_LINE = 'sys.path.insert(0, "' + "C:/work/" + 'prereasoner-data")'


def portable(value):
    """The same text without this machine's folders: a program finds pandas in the running user's site-packages, a
    script finds the repository from its own place in it; prose names the folder generically."""
    if isinstance(value, str):
        value = value.replace(USER_SITE_LINE, "import site; sys.path.append(site.getusersitepackages())")
        value = value.replace(REPO_LINE, "sys.path.insert(0, str(Path(__file__).resolve().parents[4]))")
        return value.replace(USER_SITE, "<the user's site-packages>")
    if isinstance(value, list):
        return [portable(item) for item in value]
    if isinstance(value, dict):
        return {key: portable(item) for key, item in value.items()}
    return value


def portable_tree(folder: Path) -> None:
    for path in folder.rglob("*"):
        if path.suffix == ".json":
            path.write_text(json.dumps(portable(json.loads(path.read_text(encoding="utf-8"))), indent=1, ensure_ascii=False) + "\n",
                            encoding="utf-8", newline="\n")
        elif path.suffix in (".py", ".md", ".txt"):
            path.write_text(portable(path.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def esc(value) -> str:
    return html.escape(text(value))


def main() -> None:
    target = Path(sys.argv[1])
    if (target / "questions.jsonl").exists():
        raise SystemExit(f"{target} already holds a questions file: a frozen set is not rebuilt in place")
    sources = {row["id"]: row for row in json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))}
    selected = json.loads((ROOT / "selected.json").read_text(encoding="utf-8"))
    checked = json.loads((ROOT / "checked.json").read_text(encoding="utf-8"))
    candidates = json.loads((ROOT / "candidates.json").read_text(encoding="utf-8"))
    kept_books = sorted({row["workbook_id"] for row in selected})
    (target / "workbooks").mkdir(parents=True, exist_ok=True)
    for book in kept_books:
        source = ROOT / sources[book]["file"]
        assert sha256(source) == sources[book]["sha256"], book
        shutil.copyfile(source, target / "workbooks" / source.name)

    rows = []
    for row in selected:
        source, check = sources[row["workbook_id"]], row["check"]
        rows.append({
            "id": row["id"], "workbook_file": source["file"], "sheet": row["sheet"], "question": row["question"],
            "answer_type": row["answer_type"], "gold": row["gold"], "gold_as_written": row.get("gold_as_written") or None,
            "program": portable(row["program"]), "source_url": source["url"], "domain": source["domain"], "kind": row["kind"],
            "register": row["register"], "publisher": source["publisher"], "source_page": source["landing_page"],
            "candidate_id": row["candidate_id"], "writer_note": row.get("note"),
            "independent_check_value": check["answer"], "independent_check_sheet": check.get("sheet"), "independent_check_how": check.get("how")})
    questions = target / "questions.jsonl"
    with open(questions, "w", encoding="utf-8", newline="\n") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")

    def count(key, of=rows):
        return dict(sorted(Counter(str(row[key]) for row in of).items()))

    outcomes = Counter((c["problem"] or "program prints its gold").split(":")[0] for c in candidates)
    statuses = Counter(c["status"] for c in checked)
    per_book = Counter(row["workbook_file"] for row in rows)
    manifest = {
        "name": NAME,
        "frozen": "read at a launch gate through the served entry, totals only; never read for development",
        "date": DATE,
        "description": "Held-out questions over public U.S. federal government workbooks from sites neither earlier set of ours draws on "
                       "(sets/fresh_dev, sets/fresh_frozen). Each question was written by a Claude agent from the cells of one sheet, "
                       "with a program that computes its answer; a second agent, shown the question and the workbook only (no sheet, "
                       "no answer), answered it again. A question is kept when the program prints the key, the second agent's answer "
                       "equals it, and the second agent named no other reading that gives another answer.",
        "method": {"candidates_per_workbook": 6, "registers": {"plain": "a full sentence", "terse": "as typed into a chat box"},
                   "kept_per_workbook_max": 4, "grading": "regress/eval_sets.py fresh_agree: numbers within 1e-4 relative, lists order-free, "
                   "names case- and space-insensitive, a date at the key's precision; an answer in the form the sheet writes it "
                   "(gold_as_written) is right too", "no_yes_no_questions": "a yes/no answer is right half the time by chance",
                   "sandbox": "python -I, a file of its own, no network, 180 s, static import allow-list",
                   "selection": "among agreed candidates, two in each register where a workbook has them, then a new kind, then a new answer type"},
        "questions_file": {"path": "questions.jsonl", "sha256": sha256(questions), "count": len(rows)},
        "counts": {"workbooks": len(kept_books), "workbooks_by_domain": dict(sorted(Counter(sources[b]["domain"] for b in kept_books).items())),
                   "workbooks_by_kind": dict(sorted(Counter(sources[b]["kind"] for b in kept_books).items())),
                   "questions_by_domain": count("domain"), "questions_by_answer_type": count("answer_type"), "questions_by_kind": count("kind"),
                   "questions_by_register": count("register"),
                   "pipeline": {"written": len(candidates), "after_program_rerun": dict(sorted(outcomes.items())),
                                "after_blind_check": dict(sorted(statuses.items())), "kept": len(rows)}},
        "written_by": "Claude (claude-fable-5-2) agents; no question or workbook was sent to the engine or to its closed-choice model",
        "sources": [{"id": book, "file": sources[book]["file"], "domain": sources[book]["domain"], "kind": sources[book]["kind"],
                     "agency": sources[book]["agency"], "publisher": sources[book]["publisher"], "title": sources[book]["title"],
                     "url": sources[book]["url"], "landing_page": sources[book]["landing_page"], "license": LICENSE,
                     "bytes": int(sources[book]["bytes"]), "sha256": sources[book]["sha256"], "retrieved_utc": sources[book]["retrieved_utc"],
                     "sheets": len(sources[book]["sheets"]), "questions_kept": per_book[sources[book]["file"]]} for book in kept_books],
        "excluded_sources": "every site sets/fresh_dev and sets/fresh_frozen draw on (work/used_sources.json); sites that refuse "
                            "automated downloads; data whose terms need a decision (CBP, OpenFEMA); UK OGL, EIA, SEC, Enron, Kaggle, "
                            "DataBench, WikiTableQuestions",
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    verification = {
        "dataset": NAME, "questions_sha256": manifest["questions_file"]["sha256"],
        "scored": [row["id"] for row in rows], "excluded": {},
        "owner_review": "pending: verify.html; a question the owner marks Wrong or Unsure leaves \"scored\" and is recorded under \"excluded\"",
        "policy": "The gate scores the questions listed under \"scored\". questions.jsonl is never edited after it is frozen; a later "
                  "review changes this record only.",
    }
    (target / "verification.json").write_text(json.dumps(verification, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    with open(target / "review.csv", "w", encoding="utf-8-sig", newline="") as sink:
        writer = csv.writer(sink, lineterminator="\n")
        writer.writerow(["ID", "Answer", "Verdict", "Comments", "Question", "Workbook", "Sheet", "Independently checked answer"])
        for row in rows:
            writer.writerow([row["id"], text(row["gold"]), "", "", row["question"], row["workbook_file"], row["sheet"], text(row["independent_check_value"])])

    work = target / "work"
    work.mkdir(exist_ok=True)
    for name in ("candidates.json", "checked.json", "selected.json", "sources.json", "used_sources.json", "vetted.json", "adjudications.json"):
        if (ROOT / name).exists():
            shutil.copyfile(ROOT / name, work / name)
    for folder in ("written", "verified", "writer_groups", "verify_groups"):
        if (ROOT / folder).exists():
            shutil.copytree(ROOT / folder, work / folder, dirs_exist_ok=True)
    scripts = target / "scripts"
    scripts.mkdir(exist_ok=True)
    for name in TOOLS:
        if (HERE / name).exists():
            shutil.copyfile(HERE / name, scripts / name)
    portable_tree(work)
    portable_tree(scripts)
    write_page(target, rows, manifest)
    print(json.dumps({"kept": len(rows), "workbooks": len(kept_books), "by_domain": count("domain"), "by_type": count("answer_type"),
                      "by_kind": count("kind"), "by_register": count("register"), "questions_sha256": manifest["questions_file"]["sha256"]}, indent=1))


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Unseen Set Review</title>
<style>
:root{--bg:#fafaf8;--fg:#1d1d1b;--muted:#66645e;--card:#ffffff;--line:#deddd8;--accent:#2f5d8a;--code:#f1f0ec;--right:#2e7d4f;--wrong:#b3261e;--unsure:#856000}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#171716;--fg:#ecebe6;--muted:#a19f97;--card:#21211f;--line:#3a3936;--accent:#8db6e0;--code:#2b2b28;--right:#6cc493;--wrong:#f08a80;--unsure:#e7c76a}}
:root[data-theme="dark"]{--bg:#171716;--fg:#ecebe6;--muted:#a19f97;--card:#21211f;--line:#3a3936;--accent:#8db6e0;--code:#2b2b28;--right:#6cc493;--wrong:#f08a80;--unsure:#e7c76a}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:1.4rem;margin:.2rem 0}
.bar{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:8px 0;display:flex;flex-wrap:wrap;gap:8px;align-items:center;z-index:1}
.bar button,.bar select{font:inherit;padding:4px 10px;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;cursor:pointer}
.bar input{font:inherit;padding:5px 10px;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;min-width:150px;flex:1}
.q{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:12px 0;scroll-margin-top:70px}
.q.right{border-left:5px solid var(--right)}.q.wrong{border-left:5px solid var(--wrong)}.q.unsure{border-left:5px solid var(--unsure)}
header{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.qid{font-weight:600}.tag{font-size:.8rem;color:var(--muted);border:1px solid var(--line);border-radius:10px;padding:0 7px}
.question{font-size:1.05rem;margin:.5rem 0}
.gold{margin:.3rem 0}
.meta{color:var(--muted);font-size:.88rem;overflow-wrap:anywhere}
a{color:var(--accent)}
code,pre{background:var(--code);border-radius:4px;font:13px/1.45 ui-monospace,Consolas,monospace}
code{padding:1px 4px;overflow-wrap:anywhere}
pre{padding:8px;overflow-x:auto;white-space:pre}
fieldset{border:1px solid var(--line);border-radius:6px;margin-top:8px;display:flex;flex-wrap:wrap;gap:12px;align-items:center}
.note{flex:1;min-width:160px;font:inherit;padding:3px 6px;border:1px solid var(--line);border-radius:4px;background:var(--bg);color:var(--fg)}
</style></head><body><main>
<h1>Unseen set review</h1>
<p class="meta">NAME: COUNT questions on WORKBOOK_COUNT public U.S. government workbooks. Each answer below was computed by the program shown and reached again by a second, blind check. Open the workbook, read the sheet named, and mark whether the answer is right for the question as worded. A question that could fairly be read two ways is Unsure. Your marks stay in this browser; Export writes them to a file.</p>
<div class="bar">
<select id="filter" aria-label="Filter questions"><option value="all">All</option><option value="unmarked">Unmarked</option><option value="right">Right</option><option value="wrong">Wrong</option><option value="unsure">Unsure</option><option value="health">Health</option><option value="other">Other</option><option value="plain">Plain wording</option><option value="terse">Terse wording</option></select>
<input id="search" type="search" placeholder="Search id, question, answer or workbook" aria-label="Search questions">
<span id="progress" class="meta" aria-live="polite"></span><button id="export" type="button">Export marks</button></div>
<p id="no-results" hidden>No question matches this filter.</p>
CARDS
</main>
<script>
(function(){
  var KEY = "NAME-marks";
  var marks = {};
  try { marks = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (e) { marks = {}; }
  function save(){ try { localStorage.setItem(KEY, JSON.stringify(marks)); } catch (e) {} }
  var cards = Array.prototype.slice.call(document.querySelectorAll(".q"));
  var filter = document.getElementById("filter"), search = document.getElementById("search");
  function apply(){
    var f = filter.value, query = search.value.trim().toLowerCase(), shown = 0;
    cards.forEach(function(c){
      var m = (marks[c.dataset.id] || {}).v;
      var matches = f === "all" || (f === "unmarked" && !m) || m === f || c.dataset.domain === f || c.dataset.register === f;
      var show = matches && (!query || c.textContent.toLowerCase().includes(query));
      c.hidden = !show; if (show) shown++;
    });
    document.getElementById("no-results").hidden = shown > 0;
  }
  function paint(){
    var n = 0, r = 0, w = 0, u = 0;
    cards.forEach(function(c){
      var m = marks[c.dataset.id] || {};
      ["right","wrong","unsure"].forEach(function(v){ c.classList.toggle(v, m.v === v); });
      if (m.v) { n++; if (m.v === "right") r++; if (m.v === "wrong") w++; if (m.v === "unsure") u++; }
    });
    document.getElementById("progress").textContent = n + " of " + cards.length + " marked (" + r + " right, " + w + " wrong, " + u + " unsure)";
  }
  cards.forEach(function(c){
    var id = c.dataset.id, m = marks[id] || {};
    c.querySelectorAll("input[type=radio]").forEach(function(i){
      if (i.value === m.v) i.checked = true;
      i.addEventListener("change", function(){ marks[id] = marks[id] || {}; marks[id].v = i.value; save(); paint(); });
    });
    var note = c.querySelector(".note");
    note.value = m.note || "";
    note.addEventListener("input", function(){ marks[id] = marks[id] || {}; marks[id].note = note.value; save(); });
  });
  filter.addEventListener("change", apply);
  search.addEventListener("input", apply);
  document.getElementById("export").addEventListener("click", function(){
    var blob = new Blob([JSON.stringify(marks, null, 1)], {type: "application/json"});
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = "NAME-marks.json";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function(){ URL.revokeObjectURL(a.href); }, 1000);
  });
  paint();
  apply();
})();
</script></body></html>
"""


def write_page(target: Path, rows: list[dict], manifest: dict) -> None:
    cards = []
    for row in rows:
        written = f' &middot; as the sheet writes it: <code>{esc(row["gold_as_written"])}</code>' if row.get("gold_as_written") else ""
        cards.append(f"""<article class="q" id="question-{row['id']}" data-id="{row['id']}" data-domain="{esc(row['domain'])}" data-register="{esc(row['register'])}">
<header><span class="qid">{row['id']}</span><span class="tag">{esc(row['domain'])}</span><span class="tag">{esc(row['register'])}</span><span class="tag">{esc(row['answer_type'])}</span><span class="tag">{esc(row['kind'])}</span></header>
<p class="question">{esc(row['question'])}</p>
<p class="gold"><b>Answer:</b> <code>{esc(row['gold'])}</code>{written}</p>
<p class="meta">Workbook: <a href="{esc(row['workbook_file'])}">{esc(row['workbook_file'])}</a> &middot; sheet <code>{esc(row['sheet'])}</code><br>
Source: <a href="{esc(row['source_url'])}" rel="noreferrer">download</a> &middot; <a href="{esc(row['source_page'])}" rel="noreferrer">page</a> &middot; {esc(row['publisher'])}</p>
<details><summary>How it was computed</summary><p class="meta">{esc(row.get('writer_note') or '')}</p><pre>{esc(row['program'])}</pre></details>
<details><summary>Blind check</summary><p class="meta">Answer: <code>{esc(row['independent_check_value'])}</code> &middot; sheet <code>{esc(row.get('independent_check_sheet') or '')}</code><br>{esc(row.get('independent_check_how') or '')}</p></details>
<fieldset class="mark"><legend>Your mark</legend>
<label><input type="radio" name="m-{row['id']}" value="right"> Right</label>
<label><input type="radio" name="m-{row['id']}" value="wrong"> Wrong</label>
<label><input type="radio" name="m-{row['id']}" value="unsure"> Unsure</label>
<input type="text" class="note" placeholder="note (optional)" aria-label="note for {row['id']}">
</fieldset>
</article>""")
    # the page's own marks first, the cards last: a question or a program may hold the same letters
    page = PAGE.replace("WORKBOOK_COUNT", str(manifest["counts"]["workbooks"])).replace("COUNT", str(len(rows))).replace("NAME", NAME)
    page = page.replace("CARDS", "\n".join(cards))
    (target / "verify.html").write_text(page, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
