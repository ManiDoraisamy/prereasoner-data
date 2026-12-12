"""The latency budgets (the plan of 2026-12-11), read from production's [timing] lines (engine/request_timing.py).

  python -X utf8 -m regress.latency [--days N] [--since ISO] [--file LINES]

Each chat turn's line (`[timing] chat rid=<turn>`) is joined to the engine's lines of the same turn
(`[timing] reason rid=<turn>_<n>`). A turn is warm when every engine call of it found its tables prepared
(prepared_cached, no preparation computed or waited on), first when one of them prepared or waited, and chat-only
when it called no engine. Reported: each kind's count and its p50 and p90 seconds against the budgets: a warm turn
p50 3 s and p90 7 s; a first question inside 60 s (the widest tab's). The 2 MB file's first answer 20 s after Ask
is measured where the file is known, not here: a log line names no file. Lines are read with gcloud (the project
infra/shift_traffic.sh names) or from a file of lines, one each. Exit status 1 when a budget is missed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

PROJECT = os.environ.get("PROJECT", "prereasoner-inference")
SERVICES = ("prereasoner-chat", "prereasoner-api")
WARM_P50, WARM_P90, FIRST_MAX = 3.0, 7.0, 60.0
LINE = re.compile(r"\[timing\] (chat|reason) (.*)")


def fields(text: str) -> dict[str, str]:
    """A timing line's key=value pairs."""
    return dict(part.split("=", 1) for part in text.split() if "=" in part)


def gcloud_lines(since: datetime) -> list[str]:
    """The chat and reason timing lines production wrote since ``since``."""
    services = " OR ".join(f'resource.labels.service_name="{name}"' for name in SERVICES)
    query = (f'resource.type="cloud_run_revision" AND ({services}) AND '
             f'(textPayload:"[timing] chat" OR textPayload:"[timing] reason") AND timestamp>="{since.isoformat()}"')
    out = subprocess.run(["gcloud", "logging", "read", query, "--project", PROJECT, "--format", "json", "--limit", "200000"],
                         capture_output=True, text=True, encoding="utf-8", check=True, shell=os.name == "nt").stdout
    return [entry.get("textPayload", "") for entry in json.loads(out or "[]")]


def turns(lines: list[str]) -> dict[str, dict]:
    """Each chat turn: its total seconds and its engine calls' lines."""
    chats: dict[str, dict] = {}
    calls: dict[str, list[dict]] = {}
    for line in lines:
        match = LINE.search(line)
        if not match:
            continue
        tag, values = match.group(1), fields(match.group(2))
        rid = values.get("rid", "")
        if tag == "chat":
            chats[rid] = values
        elif "_" in rid:
            calls.setdefault(rid.rsplit("_", 1)[0], []).append(values)
    return {rid: {"seconds": int(values.get("total_ms", 0)) / 1000.0, "status": values.get("status"), "calls": calls.get(rid, [])}
            for rid, values in chats.items()}


def kind_of(turn: dict) -> str:
    """warm, first or chat-only (see the module's doc)."""
    if not turn["calls"]:
        return "chat-only"
    prepared = any("prepare_table_ms" in call or "prepare_wait_ms" in call or "prepared_computed" in call for call in turn["calls"])
    return "first" if prepared else "warm"


def quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] if ordered else 0.0


def report(lines: list[str]) -> bool:
    """Print each kind's counts and quantiles against the budgets; whether every budget held."""
    by_kind: dict[str, list[float]] = {}
    for turn in turns(lines).values():
        if turn["status"] == "ok":
            by_kind.setdefault(kind_of(turn), []).append(turn["seconds"])
    held = True
    for kind in ("warm", "first", "chat-only"):
        seconds = by_kind.get(kind, [])
        if not seconds:
            print(f"{kind:9} no turns")
            continue
        p50, p90, top = quantile(seconds, 0.5), quantile(seconds, 0.9), max(seconds)
        line = f"{kind:9} {len(seconds):5} turns  p50 {p50:6.1f} s  p90 {p90:6.1f} s  max {top:6.1f} s"
        if kind == "warm":
            ok = p50 <= WARM_P50 and p90 <= WARM_P90
            line += f"  budget p50 {WARM_P50:g} s, p90 {WARM_P90:g} s: {'held' if ok else 'MISSED'}"
            held &= ok
        elif kind == "first":
            over = sum(value > FIRST_MAX for value in seconds)
            line += f"  over {FIRST_MAX:g} s: {over}: {'held' if not over else 'MISSED'}"
            held &= not over
        print(line)
    return held


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=float, default=7.0)
    parser.add_argument("--since", help="an ISO time; overrides --days")
    parser.add_argument("--file", help="a file of timing lines, one each, instead of gcloud")
    args = parser.parse_args()
    if args.file:
        with open(args.file, encoding="utf-8") as source:
            lines = source.read().splitlines()
    else:
        since = datetime.fromisoformat(args.since) if args.since else datetime.now(timezone.utc) - timedelta(days=args.days)
        lines = gcloud_lines(since)
    return 0 if report(lines) else 1


if __name__ == "__main__":
    sys.exit(main())
