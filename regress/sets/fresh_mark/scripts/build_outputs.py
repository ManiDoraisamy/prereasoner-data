"""Write the mark's sample's questions.jsonl, manifest.json and work/round.json from its own work files: every candidate
that passed both checks, at most six a workbook, chosen as fresh dev's third round chose (select_third, fresh_judge's
own text), a workbook kept with three or more; ids run FM-0001 onward. The set is walled: its questions and records are
read by programs (the dev replay, the mark's fit) and for totals, and this script prints counts only.
Usage: python -I scripts/build_outputs.py"""
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import ROOT  # noqa: E402
from sources import records  # noqa: E402

PER_WORKBOOK = 6    # at most six a workbook
AGGREGATES = ("filtered_sum", "average", "filtered_count")   # the kinds over a set of lines the round is weighted to
PRICE_IN, PRICE_OUT = 1.00, 6.00   # same assumption as gen.py
MODEL = "gemini-3.8-flash"
DATE = "2026-12-28"
KEEP_FROM = 3     # a workbook is kept with this many questions that passed both checks
SHARE_ALIKE = re.compile(r"open database licen[cs]e|odbl|share.?alike", re.I)     # a licence that binds what is built on the file: not copied here


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def clean(v):
    if isinstance(v, float):
        r = float(f"{v:.10g}")
        return int(r) if r == int(r) and abs(r) < 1e15 else r
    if isinstance(v, list):
        return [clean(x) for x in v]
    return v


def typed_gold(answer_type, v):
    v = clean(v)
    if isinstance(v, list) and len(v) == 1 and answer_type != "list":
        v = v[0]
    if answer_type == "yes_no":
        return "yes" if (v is True or str(v).strip().lower() in ("yes", "true")) else "no"
    if answer_type in ("date", "name"):
        return str(v)
    return v


def select_third(cands, per_workbook=PER_WORKBOOK):
    """Every candidate that passed both checks, at most six a workbook. Where more passed (after a top-up round) the
    round's own shape decides, each workbook alone: first one of each aggregate kind, then aggregates up to four, then
    other kinds up to two, then the rest, a second yes/no last; between equals the style the choice holds less of, then
    the earlier candidate."""
    def number(q):
        return int(q["qid"].split("#")[1])

    pool = sorted(cands, key=number)
    if len(pool) <= per_workbook:
        return pool
    chosen = []

    def rank(q):
        kinds = [c.get("kind") for c in chosen]
        aggregates = sum(k in AGGREGATES for k in kinds)
        if q.get("kind") in AGGREGATES:
            tier = 0 if q.get("kind") not in kinds else 1 if aggregates < 4 else 3
        else:
            tier = 2 if len(kinds) - aggregates < 2 else 3
        if q["answer_type"] == "yes_no" and any(c["answer_type"] == "yes_no" for c in chosen):
            tier = 4
        return tier, [c.get("style") for c in chosen].count(q.get("style")), number(q)

    while len(chosen) < per_workbook:
        chosen.append(min((q for q in pool if q not in chosen), key=rank))
    return sorted(chosen, key=number)


def usage_of(upath):
    """The Gemini usage one log records, priced at the assumed prices."""
    usage = {"calls": 0, "failed_calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0}
    by_step = {}
    if not os.path.exists(upath):
        return {**usage, "estimated_cost_usd": 0.0}
    for line in open(upath, encoding="utf-8"):
        u = json.loads(line)
        usage["calls"] += 1
        usage["failed_calls"] += 0 if u.get("ok") else 1
        usage["prompt_tokens"] += u.get("prompt", 0)
        usage["output_tokens"] += u.get("output", 0)
        usage["thinking_tokens"] += u.get("thoughts", 0)
        s = by_step.setdefault(u["step"], {"calls": 0, "prompt_tokens": 0, "output_plus_thinking_tokens": 0})
        s["calls"] += 1
        s["prompt_tokens"] += u.get("prompt", 0)
        s["output_plus_thinking_tokens"] += u.get("output", 0) + u.get("thoughts", 0)
    cost = usage["prompt_tokens"] / 1e6 * PRICE_IN + (usage["output_tokens"] + usage["thinking_tokens"]) / 1e6 * PRICE_OUT
    usage.update(by_step=by_step, model=MODEL, client="engine/llm.py generate_text (temperature 0, seed 0)",
                 assumed_price_usd_per_million={"input": PRICE_IN, "output_and_thinking": PRICE_OUT},
                 estimated_cost_usd=round(cost, 2),
                 note="Estimate from usage_metadata token counts at assumed prices above Flash-class list prices; "
                      "not a billing figure.")
    return usage


def main():
    downloads = json.load(open(os.path.join(ROOT, "work", "downloads.json"), encoding="utf-8"))
    rows, stats, src_list = [], {"generated": 0, "pass_program_vs_stated": 0, "pass_independent_check": 0,
                                 "kept": 0, "reject_reasons_first": {}, "reject_reasons_second": {}}, []
    dropped, not_downloaded, not_generated, left_out, listed = {}, [], {}, {}, 0
    selection = json.load(open(os.path.join(ROOT, "work", "render_selection.json"), encoding="utf-8"))
    for rec in records():
        sid = rec["id"]
        listed += 1
        if sid not in downloads:
            not_downloaded.append(sid)
            continue
        if not selection["sources"][sid]["generated"]:     # its rendering is outside the range given to the generator
            not_generated[sid] = selection["sources"][sid]["chars"]
            continue
        if SHARE_ALIKE.search(rec["license"]):
            left_out[sid] = rec["license"]
            continue
        d = downloads[sid]
        g1 = os.path.join(ROOT, "work", "exec1", sid + ".json")
        g2 = os.path.join(ROOT, "work", "exec2", sid + ".json")
        qs = json.load(open(g2 if os.path.exists(g2) else g1, encoding="utf-8"))["questions"] \
            if os.path.exists(g1) else []
        stats["generated"] += len(qs)
        for q in qs:
            r1 = q.get("reject1") or "kept"
            stats["reject_reasons_first"][r1] = stats["reject_reasons_first"].get(r1, 0) + 1
            if q.get("pass1"):
                stats["pass_program_vs_stated"] += 1
                r2 = q.get("reject2") or ("kept" if q.get("pass2") else "not checked")
                stats["reject_reasons_second"][r2] = stats["reject_reasons_second"].get(r2, 0) + 1
        passed = [q for q in qs if q.get("pass2")]
        stats["pass_independent_check"] += len(passed)
        chosen = select_third(passed)
        if len(chosen) < KEEP_FROM:
            dropped[sid] = len(chosen)
            continue
        for q in chosen:
            rows.append({
                "workbook_file": "workbooks/" + d["file"], "sheet": q.get("sheet") or None,
                "question": q["question"], "answer_type": q["answer_type"],
                "gold": typed_gold(q["answer_type"], q["result"]),
                "program": q["program"], "source_url": rec["url"], "source_page": rec["landing_page"],
                "zip_member": rec["member"], "publisher": rec["publisher"], "domain": rec["domain"],
                "kind": q.get("kind"), "generator_stated_answer": q["answer"],
                "independent_check_value": clean(q.get("check_result")),
                "independent_check_stated_answer": q.get("check_stated"),
                "independent_check_program": q.get("check_program"), "candidate_id": q["qid"],
                "style": q.get("style") or "full"})
        src_list.append({"id": sid, "file": "workbooks/" + d["file"], "domain": rec["domain"],
                         "publisher": rec["publisher"], "url": rec["url"], "zip_member": rec["member"],
                         "landing_page": rec["landing_page"], "license": rec["license"],
                         "license_url": rec["license_url"], "bytes": d["bytes"], "sha256": d["sha256"],
                         "retrieved_utc": d["retrieved_utc"], "questions_kept": len(chosen)})
    for i, r in enumerate(rows):
        r["id"] = f"FM-{i + 1:04d}"
    order = ["id", "workbook_file", "sheet", "question", "answer_type", "gold", "program", "source_url", "domain"]
    rows = [{**{k: r[k] for k in order}, **{k: v for k, v in r.items() if k not in order}} for r in rows]
    stats["kept"] = len(rows)
    qpath = os.path.join(ROOT, "questions.jsonl")
    with open(qpath, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def count(key):
        out = {}
        for r in rows:
            out[r[key]] = out.get(r[key], 0) + 1
        return dict(sorted(out.items()))

    wb_by_domain = {}
    for s in src_list:
        wb_by_domain[s["domain"]] = wb_by_domain.get(s["domain"], 0) + 1
    usage = usage_of(os.path.join(ROOT, "work", "usage.jsonl"))
    round_record = {"date": DATE, "rule": f"every source downloaded and rendered with {KEEP_FROM} or more questions that passed both "
                    "checks; no split: the whole round is the mark's sample", "sources": listed, "survivors": len(src_list),
                    "dropped": dropped, "not_downloaded": not_downloaded, "not_generated": not_generated,
                    "not_generated_rule": selection["rule"], "left_out_for_licence": left_out,
                    "left_out_for_licence_rule": "a file under a share-alike database licence is not copied here: every kept "
                                                 "file is public domain or under an attribution-only open licence"}
    with open(os.path.join(ROOT, "work", "round.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(round_record, f, indent=1)
    overlap = json.load(open(os.path.join(ROOT, "work", "overlap_check.json"), encoding="utf-8"))
    manifest = {
        "name": "fresh-mark-20261228",
        "purpose": "the mark's sample (the owner's \"Buy it\", 2026-12-27): answers on public workbooks no rule was written "
                   "from, so that the mark formula (training/marks/fit.py) is fitted on answers outside the development "
                   "sets. Read by programs, for that fit and for totals; never opened for development",
        "date": DATE,
        "description": "Questions over real public government spreadsheets (open licences or public-domain terms, each "
                       "file's in its source row). Questions and pandas programs written by Gemini from a text rendering "
                       "of each sheet; gold = the program's result, kept only when it matched Gemini's stated answer and "
                       "a second, independent Gemini pass (no first answer shown) computed the same value with its own "
                       "program.",
        "method": {"built_in": "regress/sets/fresh_dev's pipeline as its third round ran it (scripts copied here; gen.py "
                               "with this round's own log and stop), in this folder from the first step",
                   "candidates_per_workbook": "6: at least four aggregates over a set of lines the question describes "
                                              "(a filtered_sum, an average, a filtered_count and one more sum or "
                                              "average), two of other kinds; three of the six worded as typed into a "
                                              "chat box (style terse), the others full; no top-up round",
                   "kept_per_workbook_max": PER_WORKBOOK,
                   "selection": "every candidate that passed both checks; where more than six passed, select_third",
                   "dropped": round_record["rule"],
                   "not_generated": f"{len(not_generated)} of the {listed} sources: " + selection["rule"],
                   "sources_chosen": overlap["chosen"],
                   "number_tolerance": "0.5% relative", "text": "case-insensitive, whitespace-normalized",
                   "lists": "compared as sets", "sandbox": "python -I subprocess, temp working directory, "
                   "90 s timeout, network blocked, static import allow-list",
                   "independent_check": "none by hand"},
        "questions_file": {"path": "questions.jsonl", "sha256": sha256(qpath), "count": len(rows)},
        "counts": {"sources": round_record["sources"], "workbooks": len(src_list), "workbooks_by_domain": wb_by_domain,
                   "workbooks_with_questions": sum(1 for s in src_list if s["questions_kept"]),
                   "questions_by_domain": count("domain"), "questions_by_answer_type": count("answer_type"),
                   "questions_by_kind": count("kind"), "questions_by_style": count("style"), "pipeline": stats},
        "gemini_usage": usage,
        "overlap": overlap["checked"],
        "sources": src_list,
    }
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
    print(json.dumps({"kept": len(rows), "workbooks": len(src_list), "workbooks_by_domain": wb_by_domain,
                      "by_domain": count("domain"), "by_type": count("answer_type"), "by_kind": count("kind"),
                      "by_style": count("style"), "pipeline": stats, "est_cost": usage["estimated_cost_usd"],
                      "calls": usage["calls"]}, indent=1))


if __name__ == "__main__":
    main()
