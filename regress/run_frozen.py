"""The frozen read: our frozen questions on public US government workbooks through the served entry and the retry each
mark owes, as regress/run_dev_decisions.py --served measures the dev sets (ServedEntry: engine/knowledge.py
KnowledgeReasoner.serve inside an analysis execution context on its own request database, then
KnowledgeReasoner.settled). --set unseen reads regress/sets/fresh_unseen (208 questions on 52 workbooks from sites the
other sets do not draw on, each key reached again by a blind check); --set frozen reads regress/sets/fresh_frozen (the
212 its review found right, read on 2026-11-28 and spent). A launch gate reads a set once; neither is read for
development. --set judge reads regress/sets/fresh_judge (the judge halves of fresh dev's third and fourth rounds, 296 questions on
52 workbooks): the totals a change written from a find half is judged by, read for every such change and never
for development. --set unread reads regress/sets/fresh_unread (the never-read set, 2026-12-08: fresh dev's fifth round
on public federal, state, county and city workbooks, moved there whole before any question was read): the accuracy
table's never-read row. --upload sends each workbook as a client does (run_dev_decisions.uploaded_tables): sidebar, the Google
Sheets sidebar's payload, the tab the question was written on first and eight tabs at most; web, the web upload's,
which refuses a workbook of more than eight worksheets. Without it the engine is given the whole file.

Totals only. No question, answer, reading or id is printed, and the report written to
regress/sets/frozen_reads/<date>-<tag>.json holds counts alone: how many answers are right before the retry (the
engine's own), after it, and with the Retry of every likely-wrong answer clicked too (clicked_right, as
run_dev_decisions --served counts it), what the person gets (an answer, a question back, a chat reply, an error), and
the counts by mark, by route, by answer form and by domain, and the errors by kind (the error's type and the limit a
refused upload names, never its text). --resume asks a question whose request erred again.

--system neon|opus reads the same set by a model alone, as regress/run_public.py reads our dev sets by one (the
retry's own prompt over each workbook as a client sends it, one written query a question, graded by the set's key;
neon-answer|opus-answer: the model reads the workbook's whole tables and answers, no query, run_public.run_reader):
the row of the accuracy table a launch fills (owner, 2026-11-29). Its report holds counts alone too (right, and what
each question came to: right, wrong, called unanswerable, failed, refused by the clients' limits), with the run's spend;
--cap stops it at a dollar amount. A run's own progress file (regress/results/frozen/<tag>/progress.jsonl:
an id and its outcome per question, for --resume) stays on the machine that ran it and is not for reading; the keep
gate (regress/run_public.py --gate --judge) counts two reads' files against each other, counts alone.

Needs a live Postgres (KB_PG_*) and the deployment's GOOGLE_API_KEY: the bodies the recorded answers lack are sent to
the Decisions API and kept in regress/sets/calls, and the retry model's answers in regress/sets/retry_calls, so the
read can be replayed. The messy benchmark's frozen split is read by its own owner (python -m regress.run_messy
--split frozen), which also reports totals only.

usage: python -X utf8 -m regress.run_frozen --set unseen|frozen|judge|unread --tag NAME [--upload [sidebar|web]] [--threads 4] [--resume]
       python -X utf8 -m regress.run_frozen --set unseen|judge|unread --tag NAME --system neon|opus|neon-answer|opus-answer [--cap 15] [--resume]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time

import engine.llm as llm
import regress.run_dev_decisions as dev
from engine.tables import LIKELY_WRONG
from regress import eval_sets

READS = eval_sets.SETS / "frozen_reads"
SETS = {"unseen": ("freshunseen", "fresh_unseen", eval_sets.fresh_unseen), "frozen": ("freshfrozen", "fresh_frozen", eval_sets.fresh_frozen),
        "judge": ("freshjudge", "fresh_judge", eval_sets.fresh_judge), "unread": ("freshunread", "fresh_unread", eval_sets.fresh_unread)}
UPLOADS = {"sidebar": "sidebar", "web": "file"}     # --upload -> the way run_dev_decisions.uploaded_tables sends a file


def totals(rows: list[dict]) -> dict:
    """Counts alone: right before and after the retry, what the person gets, and each by mark, route, form and domain."""
    def tally(key: str, right: str) -> dict:
        groups: dict = {}
        for row in rows:
            of = groups.setdefault(str(row.get(key)), {"n": 0, "right": 0})
            of["n"] += 1
            of["right"] += bool(row[right])
        return dict(sorted(groups.items()))

    errors: dict = {}
    for row in rows:
        if row["first"] in (dev.ERROR, dev.REFUSED):
            errors[str(row.get("why"))] = errors.get(str(row.get("why")), 0) + 1
    return {"n": len(rows), "first_right": sum(row["first_right"] for row in rows), "final_right": sum(row["final_right"] for row in rows),
            "clicked_right": sum(bool(row.get("clicked_right", row["final_right"])) for row in rows),
            "first": tally("first", "first_right"), "final": tally("final", "final_right"), "level": tally("level", "first_right"),
            "route": tally("route", "first_right"), "retried": tally("retried", "final_right"),
            "form": tally("form", "final_right"), "domain": tally("domain", "final_right"), "why": dict(sorted(errors.items()))}


def error_class(error: Exception) -> str:
    """What a request that raised was, without the workbook's words (an error's text names the sheet, and a read keeps
    no word of a walled set): the error's type and, for a limit the upload is refused by, the limit it names."""
    said = re.sub(r"\"[^\"]*\"|'[^']*'|“[^”]*”", "", str(error))     # a sheet's or a value's name, quoted, is never kept
    limit = re.search(r"(?:at most|more than) [\d,]+ [a-z][a-z ]*|(?:an? )?[a-z ]*\btoo (?:large|many [a-z]+)", said)
    return f"{type(error).__name__}: {limit.group(0).strip()}" if limit else type(error).__name__


def alone(args, name: str, folder: str, items, commit: str, dirty: bool) -> int:
    """The set read by a model alone (--system): one written query a question over the workbook as a client sends it,
    counts only."""
    import collections

    import regress.run_public as public
    run = f"frozen-{args.tag}"
    ledger = public.Ledger(run, args.cap)
    out = dev.ROOT / "regress" / "results" / "frozen" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    progress = out / f"progress-{args.system}.jsonl"
    held = {}
    if args.resume and progress.exists():
        held = {row["id"]: row for row in (json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines() if line.strip())}
        # a failed call is asked again, and a refused workbook read again: no model saw it, and the workbook it could not
        # read (an archive group not yet fetched, an importer since fixed) may be readable now
        held = {key: row for key, row in held.items() if row.get("outcome") not in ("failed", "refused")}
    started = time.time()
    with open(progress, "w", encoding="utf-8", newline="\n") as sink:
        for row in held.values():
            sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        sink.flush()
        # the run's own progress lines hold a count, the time and the spend: no question, answer or id
        read = public.run_reader if args.system in public.READERS else public.run_frontier
        read(args.system, items, sink, set(held), ledger, f"{datetime.date.today().isoformat()}-{args.tag}-{name}-{args.system}-{os.getpid()}", args.threads)
    rows = [json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines() if line.strip()]
    forms, domains = {item.id: item.form for item in items}, {item.id: item.family for item in items}

    def tally(of: dict) -> dict:
        groups: dict = {}
        for row in rows:
            held = groups.setdefault(str(of.get(row["id"])), {"n": 0, "right": 0})
            held["n"] += 1
            held["right"] += bool(row.get("right"))
        return dict(sorted(groups.items()))

    report = {"set": folder, "questions": len(items), "tag": args.tag, "date": datetime.date.today().isoformat(), "system": args.system,
              "upload": "sidebar", "commit": commit, "dirty": dirty, "seconds": round(time.time() - started, 1), "spend_usd": round(ledger.total(), 2),
              "totals": {"n": len(rows), "right": sum(bool(row.get("right")) for row in rows),
                         "outcome": dict(sorted(collections.Counter(str(row.get("outcome")) for row in rows).items())),
                         "form": tally(forms), "domain": tally(domains)}}
    READS.mkdir(parents=True, exist_ok=True)
    target = READS / f"{report['date']}-{args.tag}-{args.system}.json"
    target.write_bytes((json.dumps(report, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    print(json.dumps(report["totals"]), flush=True)
    print(f"-> {target}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--set", required=True, choices=sorted(SETS), dest="which")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--upload", nargs="?", const="sidebar", choices=sorted(UPLOADS),
                        help="send each workbook as a client does: sidebar (default), or web")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--resume", action="store_true", help="skip the questions this tag's progress file already answered (an error is asked again)")
    parser.add_argument("--system", choices=("neon", "opus", "sonnet", "haiku", "neon-answer", "opus-answer", "sonnet-answer", "haiku-answer"),
                        help="read the set by this model alone, in place of the served entry: writing one query, or answering from the whole tables")
    parser.add_argument("--cap", type=float, default=15.0, help="with --system: stop at this many dollars of API spend")
    args = parser.parse_args()
    eval_sets.use_vector_source(args.threads)
    # the code this run reads with is the code loaded now: its commit is read before the first question, not after the last
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True).stdout.strip())
    name, folder, load = SETS[args.which]
    if args.system:
        with dev.capturing():
            items = load()
        return alone(args, name, folder, items, commit, dirty)
    upload = UPLOADS.get(args.upload)
    out = dev.ROOT / "regress" / "results" / "frozen" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    batch = f"{datetime.date.today().isoformat()}-{args.tag}-{name}-{os.getpid()}"
    replay = dev.Replay(eval_sets.CallStore(eval_sets.CALLS, batch), out / "misses", True)
    llm.DECISIONS_TRANSPORT = replay
    query_replay = dev.QueryReplay(eval_sets.CallStore(dev.RETRY_CALLS, batch), out / "misses", True)     # a served read: its retries are sent and kept
    llm.QUERY_TRANSPORT = query_replay
    with dev.capturing():
        items = load()
    progress = out / "progress.jsonl"
    from regress.run_public import confirm_stamp, stamp_run
    if not args.resume and (out / "stamp.json").exists():
        (out / "stamp.json").unlink()     # a read begun again from its first question is measured on the engine loaded now
    stamp = stamp_run(out)     # the engine this read is measured on, before its first question (the keep gate reads it)
    measured = []
    if args.resume and progress.exists():
        measured = dev.asked_again([json.loads(line) for line in progress.read_text(encoding="utf-8").splitlines() if line.strip()])
    done = {row["id"] for row in measured}
    entry = dev.ServedEntry()
    started = time.time()
    book, tables = None, None
    with open(progress, "w", encoding="utf-8", newline="\n") as sink:
        for row in measured:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        sink.flush()
        for at, item in enumerate(items):
            if item.id in done:
                continue
            clock = time.perf_counter()
            try:
                if dev.workbook_key(item, upload) != book:
                    book, tables = dev.workbook_key(item, upload), dev.tables_of(item, upload)
                first, final = entry.ask(tables, item.question, dev.in_view(item, upload, tables))
                row = dev.served_row(item, name, first if isinstance(first, dict) else {}, final if isinstance(final, dict) else {})
                if row["level"] == LIKELY_WRONG and row["first"] == "answer":     # the Retry a likely-wrong answer offers, clicked
                    row["clicked_right"] = dev.served_outcome(item, entry.click(tables, item.question, final, dev.in_view(item, upload, tables)))[1]
                row["why"] = ("no rows" if row["level"] else "served error") if row["first"] == "error" else None
            except Exception as error:     # an upload the importer refuses is the product's answer; anything else is asked again
                row = {"id": item.id, "set": name, "route": None, "level": None, "first": dev.failure(error), "first_right": False,
                       "final": dev.failure(error), "final_right": False, "retried": False, "why": error_class(error)}
            row = {key: row[key] for key in ("id", "route", "level", "first", "first_right", "final", "final_right", "retried", "clicked_right", "why")
                   if row.get(key) is not None or key not in ("clicked_right", "why")}
            row.update(form=item.form, domain=item.family, seconds=round(time.perf_counter() - clock, 1))
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
            sink.flush()
            measured.append(row)
            if (at + 1) % 20 == 0:     # progress without outcomes
                print(f"{at + 1}/{len(items)} {round(time.time() - started)}s", flush=True)
    confirm_stamp(out)
    report = {"set": folder, "questions": len(items), "tag": args.tag, "date": datetime.date.today().isoformat(),
              # what the read was measured with as it began (its stamp): a resumed read reports the read's, not the resume's
              "upload": args.upload, "commit": stamp.get("commit", commit), "dirty": stamp.get("dirty", dirty), "engine_hash": stamp["engine_hash"],
              "measure": stamp.get("measure"), "settings": stamp.get("settings"),
              "calls_batch": batch, "retry_tokens_sent": list(query_replay.tokens), "seconds": round(time.time() - started, 1),
              "totals": totals(measured), **{key: value for key, value in dev.whole(measured, items).items() if key != "error_ids"}}     # counts only
    READS.mkdir(parents=True, exist_ok=True)
    target = READS / f"{report['date']}-{args.tag}.json"
    target.write_bytes((json.dumps(report, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    print(json.dumps(report["totals"]), flush=True)
    if not report["whole"]:
        print(f"incomplete: {report['errors']} unmeasured, {report['missing']} missing, {report['repeated']} repeated, "
              f"{report['outside']} outside the set; --resume asks them again", flush=True)
    print(f"-> {target}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
