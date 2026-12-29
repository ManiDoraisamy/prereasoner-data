"""The public benchmark (owner, 2026-11-22): standard table-QA sets, the engine against frontier models, and the training
questions read for diagnosis, through the one own-data selection.

Sets (regress/eval_sets.py loads them; a sample is a committed list of ids, regress/sets/public/samples/<set>.json):
  databench-test   DataBench (SemEval-2025 Task 8) test, datasets 066-080, all 522 questions, graded by databench_eval's
                   own default_compare. Three datasets (067, 068, 079: 101 questions) exceed the product's upload
                   limits (engine/request_validation.py; refused_books), which every client enforces, so the engine
                   refuses those sheets; the frontier models get them.
  wtq-test         the benchmark's 1,000 of WikiTableQuestions' 4,344 test questions (seed 20261122)
  wtq-fresh        a fresh 1,000 of the 3,344 that sample left out (seed 20261123): the confirmation of 2026-11-23
  wtq-<name>       any further sample made with --new-sample (its seed and the samples it leaves out are recorded)
  hitab-test       HiTab's test questions on the statistical reports' tables (Statistics Canada, NSF; 1,286), a seeded
                   500 (samples/hitab-test.json, seed 20261202), each table as its tab: its title over its hierarchical
                   header and cells, its merged regions merged, its row hierarchy as the lines' indents (from
                   2026-12-04; eval_sets._hitab_indents); graded by eval_sets.hitab_grader (the gold list, a number at
                   the gold's decimals)
  hitab-dev        a seeded 300 of HiTab's dev questions on the same reports' tables (samples/hitab-dev.json, seed
                   20261204; HiTab splits by table, so no table of it is a test table): the find set, read for
                   diagnosis, never a gate
  hitab-judge      every HiTab dev question on a table that holds none of hitab-dev's (samples/hitab-judge.json; 296 on
                   108 tables): read in totals only, by the keep gate
  wtq-train        seeded WikiTableQuestions training questions SQUALL annotates, with SQUALL's human-written query (the
                   find set, read for diagnosis; --skip and --size choose which); never a gate
  wtq-train-open   seeded training questions SQUALL does not annotate (a fifth of training, the questions its SQL did not
                   write; test questions are not screened so): read for diagnosis, never a gate
  databench-train  DataBench train 001-049 (at most 60,000 rows), 400 seeded questions; never a gate
  databench-unread the same seeded order's questions after those 400 (368 on the same 38 datasets): read in totals only,
                   by the keep gate
  freshdev, messy  our own dev sets (regress/run_dev_decisions.py serves them), read here by the models that write every
                   query only: each workbook as a client sends it (fresh dev as the Sheets sidebar reads it, messy as a
                   client's upload), every worksheet one table under its first line, so that the table of accuracy holds
                   each model alone on every row. A workbook the clients refuse is read by no model (outcome refused).
  wtq-dev, databench-dev
                   the dev replay's 300 questions of each public dataset, read by the same models only, for diagnosis
Systems:
  engine       the Decisions path alone (engine/tables.py TableQuery.select_query): the erred answer's likeliest pick
               is its answer, no model writes a query. Its records hold every listed answer's grade (built right) and
               the mark it is served with (kind, and level: one of the four, engine/tables.py level_of), the choice's
               own. A run recorded before 2026-11-27 holds the marks a second judge (Gemini 4 Neon) also set (doubt).
  prereasoner  the same, served: an erred answer retried by Gemini 4 Neon's written query (engine/retry.py); a failed
               retry serves the erred pick. An answer served likely wrong offers the same retry on a click: its record
               holds what the click gives (click, clicked), and the summary counts the set with every such answer
               clicked beside the set as served ("prereasoner, likely wrong retried too").
  neon, opus, fable
               Gemini 4 Neon at its default thinking, Claude Opus 5.5 at its default effort (medium) and Claude Fable
               5.2 at its default effort (high) write the query for
               every question: the retry's own prompt (columns with their types, the row count, the first rows, the
               values of short text columns, the answer in the first output column) over the question's table as
               the dataset ships it, one SQL table (raw_tables). The query runs through the same guard, read-only,
               with the same one repair, on the full table, graded as the engine's rows are. Until 2026-11-27 the
               answer-format rule was a line this run added to the prompt; it is the retry's own now
               (engine/retry.py ANSWER_FIRST), the request sent is the same text, and an answer recorded before then
               is found by the body it was recorded under (recorded_key).
  sonnet, haiku
               Claude Sonnet 5.5 (default effort high) and Claude Haiku 5.5 (default medium), as neon and opus: the frontier's stand-in for
               progress checks between launches (owner, 2026-11-30), each other model's figure read from its
               ratio to Sonnet on the same questions; the real models are read at a launch
  neon-answer, opus-answer, fable-answer, sonnet-answer, haiku-answer
               the same models as black boxes (owner, 2026-11-30): each question's whole tables in the prompt as
               CSV (READ_SYSTEM), the answer back as a list of values, no query; a workbook's questions asked one
               after another so the provider's cache serves its tables. A request estimated past READ_TOKENS is not
               sent (outcome "too long", counted wrong). Graded as the engine's rows are, each value one row; on the
               messy set (READ_ROWS_SETS), whose keys grade a label beside its figure, the answer is rows.

Every API answer is kept by its request body's hash: the Decisions API's in regress/sets/calls, each written model's in
regress/sets/public/calls/<system>/, so a rerun replays it and a clone reproduces the records. New answers go to this
run's own batch; python -m regress.eval_sets pack compresses them before they are committed. Spend is metered per run
(regress/results/public/<run>/spend/), and no new call is sent once it reaches --cap dollars.
Records: regress/results/public/<run>/<set>/<system>.jsonl; --keep packs them into regress/sets/public/records/<run>/.

The keep rule (owner, 2026-12-05): a change to the engine is judged on questions no one read while writing it, never
on the sets its rules were written from. --gate compares a candidate's runs with its base's on the GATE sets
(WikiTableQuestions' fresh3 sample, databench-unread, hitab-judge: each run whole, engine alone) and on round three's
judge half through the served entry (regress/run_frozen.py --set judge --upload, BASE_TAG and CANDIDATE_TAG its two
reads), counts alone; a read that holds a served error (a refused database connection, the run's and not the
engine's) is asked again (run_frozen.py --resume) before it is judged. The change is kept when it loses no more first answers than it wins there and its answers given
unmarked and wrong do not rise; it is an accuracy gain only when, kept, it wins more than it loses at a sign test's
p < GATE_P. The record (regress/sets/gates/<date>-<candidate>.json: the counts, the verdict, the commit and the hash of
the engine's files measured) is what regress/run_dev_decisions.py --keep asks for (--gate) wherever the engine's files
differ from HEAD's. Fresh dev, the dev replay's sets and HiTab's find sample decide no keep.

usage: python -X utf8 -m regress.run_public --run NAME --set SET --system SYSTEM [--limit N] [--threads N] [--cap 30] [--skip N --size N]
       python -X utf8 -m regress.run_public --new-sample NAME --size 1000 --seed S      (a fresh WikiTableQuestions test sample)
       python -X utf8 -m regress.run_public --compare RUN_A RUN_B --set SET [--system engine]
                   (right, built and the marks of each run, wins and losses; the engine system reads a served
                   run for the engine's own answers, so a release's served run compares with the engine before it)
       python -X utf8 -m regress.run_public --summary RUN
       python -X utf8 -m regress.run_public --gate BASE_RUN CANDIDATE_RUN --judge BASE_TAG CANDIDATE_TAG
                   (the keep rule: a change to the engine is kept only on questions never read; see gate())
       python -X utf8 -m regress.run_public --census RUN          (wtq-train: the misses by SQUALL query family)
       python -X utf8 -m regress.run_public --oracle RUN [--boost 4]   (wtq-train: what a reading naming SQUALL's columns builds)
       python -X utf8 -m regress.run_public --run NAME --set wtq-train --size 2100 --squall "max .* - min"   (one SQUALL family)
       python -X utf8 -m regress.run_public --run NAME --set wtq-train-open --size 2251 --match "PATTERN"   (one family by its text)
       python -X utf8 -m regress.run_public --run NAME --set wtq-train --size 9070 --books FILE   (the questions on the tables a reading change touches)
       python -X utf8 -m regress.run_public --run NAME --set wtq-train --size 3125 --order-read [QUESTION]
                   (the questions whose order call reads an option of its named question: line_order, the first or last
                   lines, by default; series_figure, a median or a standard deviation)
       python -X utf8 -m regress.run_public --run NAME --set wtq-train --size 3125 --ids FILE   (the questions FILE lists: another run's subset, for its before)
       python -X utf8 -m regress.run_public --run NAME-1 --set SET --system SYSTEM --shard 1 3   (one of three parts, by workbook; then --run NAME --set SET --system SYSTEM --merge NAME-1 NAME-2 NAME-3)
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import gzip
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import engine.llm as llm
from engine.artifact_provenance import fingerprint_paths
from regress import eval_sets

PUBLIC = eval_sets.SETS / "public"
SAMPLES = PUBLIC / "samples"
WORK = eval_sets.REPO / "regress" / "results" / "public"
FRONTIER = ("neon", "opus", "fable", "sonnet", "haiku")     # the systems in which a model writes the query for every question
READERS = ("neon-answer", "opus-answer", "fable-answer", "sonnet-answer", "haiku-answer")     # the systems in which a model reads the whole tables and answers, no query
# The engine's own path with its closed questions answered by a teacher shown each question's gold program (Taught):
# the stage map's reader that knew the answer's computation. Diagnosis on sets with gold programs, never a gate.
TAUGHT = "taught"
SYSTEMS = ("engine", "prereasoner", TAUGHT, *FRONTIER, *READERS)
# Our own dev sets, read by the models that write every query (the owner's table, 2026-11-29: each model alone on every row): a
# workbook as a client sends it, every worksheet one table under its first line (run_dev_decisions.UPLOADS).
OWN_SETS = {"freshdev": ("fd/", "sidebar"), "messy": ("messy", "grids")}     # named as the dev replay names them
# The frozen fresh sets, by their items' id prefix: read only by regress/run_frozen.py, in totals, never by this run's --set.
FROZEN_UPLOADS = {f"{prefix}/": "sidebar" for prefix in eval_sets.FRESH_ROOTS if prefix != "fd"}     # every fresh set but fresh dev (OWN_SETS)
# The dev replay's samples of the two public datasets (regress/run_dev_decisions.py: 300 questions each), read by the
# same models for diagnosis: which questions the engine misses and a model answers, with the query it wrote.
DEV_SAMPLES = {"wtq-dev": "wtq", "databench-dev": "databench"}
CLICKED = "prereasoner, likely wrong retried too"     # a summary's line: the served set with every likely-wrong answer's Retry clicked
NEON_MODEL, OPUS_MODEL, FABLE_MODEL, SONNET_MODEL, HAIKU_MODEL = "gemini-4-neon", "claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5"
# Dollars per million tokens (input; output with thinking) on 2026-11-22: OpenRouter's model list for Gemini 4 Neon, the
# Claude API's price table for Opus 5.5, Google's Decisions API page for gemini-decision-1 (no output charge; Google
# priced gemini-decision-2 the same at its launch, 2026-12-15). Fable 5.2: the Claude API's price table on 2026-11-27.
PRICES = {"decisions": (0.10, 0.0), "retry": (3.0, 15.0), "neon": (3.0, 15.0), "opus": (4.0, 20.0), "fable": (8.0, 40.0),
          "neon-answer": (3.0, 15.0), "opus-answer": (4.0, 20.0), "fable-answer": (8.0, 40.0),
          # Claude Sonnet 5.5 (the Claude API's price table, 2026-11-30): the frontier's cheap stand-in for progress checks
          "sonnet": (2.0, 10.0), "sonnet-answer": (2.0, 10.0),
          # Claude Haiku 5.5: 0.10 / 0.50 up to a 100K-token prompt, 0.50 / 2.50 beyond (a whole table is read at the latter)
          "haiku": (0.10, 0.50), "haiku-answer": (0.50, 2.50),
          TAUGHT: (4.0, 20.0)}     # Opus 5.5, the teacher
DATABENCH_TRAIN, DATABENCH_TRAIN_SEED = 400, 20261122
GATE = ("wtq-fresh3", "databench-unread", "hitab-judge")     # the public sets a kept change is judged on: read in totals only
GATE_P = 0.05     # a kept change is an accuracy gain only below this sign test p
FIND = ("hitab-dev", "databench-train", "wtq-train")     # the find sets, each read for diagnosis and never a gate: an engine run of one keeps each question's decisions (run_dev_decisions.decided_rows), which the mark is fitted on beside dev's (training/marks/fit.py --find)
GATES = eval_sets.SETS / "gates"


class BudgetStop(RuntimeError):
    """The cap is reached: no new call is sent."""


class Ledger:
    """Spend of one run, one file per ledger (parallel runs never write one file); the cap is checked on the sum. A
    process id alone does not name one: each of the cloud gate's containers runs its set as pid 1 (2026-12-16)."""

    def __init__(self, run: str, cap: float):
        self.cap, self.lock, self.stopped = cap, threading.Lock(), False
        self.folder = WORK / run / "spend"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / f"{os.getpid()}-{uuid.uuid4().hex}.json"
        self.held: dict[str, dict] = {}

    def total(self) -> float:
        usd = 0.0
        for path in self.folder.glob("*.json"):
            for _ in range(5):
                try:
                    usd += sum(entry["usd"] for entry in json.loads(path.read_text(encoding="utf-8")).values())
                    break
                except (OSError, ValueError):
                    time.sleep(0.05)
        return usd

    def check(self) -> None:
        if self.stopped or self.total() >= self.cap:
            self.stopped = True
            raise BudgetStop(f"API spend reached the ${self.cap:g} cap")

    def add(self, system: str, tokens_in: int, tokens_out: int) -> None:
        price = PRICES[system]
        with self.lock:
            entry = self.held.setdefault(system, {"calls": 0, "input": 0, "output": 0, "usd": 0.0})
            entry["calls"] += 1
            entry["input"] += int(tokens_in)
            entry["output"] += int(tokens_out)
            entry["usd"] = round((entry["input"] * price[0] + entry["output"] * price[1]) / 1e6, 4)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.held), encoding="utf-8")
            for attempt in range(20):     # Windows refuses the replace while another process reads the file
                try:
                    os.replace(temporary, self.path)
                    break
                except PermissionError:
                    time.sleep(0.05 * (attempt + 1))


class Decisions:
    """engine.llm's Decisions transport over the recorded answers: a body they hold is replayed, a new one sent (after
    the ledger's check) and kept in this run's batch."""

    def __init__(self, ledger: Ledger, batch: str):
        self.ledger, self.send = ledger, llm.DECISIONS_TRANSPORT
        self.store = eval_sets.CallStore(eval_sets.CALLS, batch)

    def __call__(self, payload: bytes) -> dict:
        digest = llm.decision_hash(payload)
        held = self.store.get(digest)
        if held is None:
            self.ledger.check()
            answer = self.send(payload)
            self.ledger.add("decisions", int(answer.get("tokens") or 0), 0)
            held = {"answers": answer["answers"], "tokens": answer["tokens"]}
            self.store.keep(digest, held)
        return {"answers": held["answers"], "tokens": held["tokens"]}


class Recorded:
    """engine.llm's query transport over one written model's recorded answers (its own folder, since each system
    rewrites the same body its own way): a body held is replayed; a new one sent (after the ledger's check) and kept."""

    def __init__(self, name: str, ledger: Ledger, send, batch: str, meter: str | None = None, key=llm.decision_hash):
        self.name, self.ledger, self.send, self.meter, self.key = name, ledger, send, meter or name, key
        self.store = eval_sets.CallStore(PUBLIC / "calls" / name, batch)

    def __call__(self, payload: bytes) -> dict:
        digest = self.key(payload)
        held = self.store.get(digest)
        if held is not None:
            return held
        self.ledger.check()
        answer = self.send(payload)
        usage = answer.get("usage") or {}
        self.ledger.add(self.meter, int(usage.get("promptTokenCount") or 0),
                        int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0))
        self.store.keep(digest, answer)
        return answer


# What a teacher says a closed call's options lack for the program's computation (Taught), in the order the stage map
# takes them when the taught reading builds no right answer either: the first a question's calls name.
LACKING = ("sheet", "offered", "operation", "nothing")
TAUGHT_SYSTEM = (
    "You label how a spreadsheet question engine should read one question. The engine shows a sheet as STATE (its "
    "tables, columns with their kinds and example cells, or what one call needs), then asks closed questions, each "
    "with its options. You are also shown a program that computes the question's right answer from the workbook "
    "file, and that answer. For each closed question pick the one option that matches what the program computes "
    "(the columns it reads, the rows it keeps, the values and numbers it compares with, the operation it does); pick "
    "none where the program does not use what the question asks about, and for a question about the listed answers, "
    "the one that equals the right answer. Then say what the options lack, if anything, for the program's "
    "computation: sheet (the sheet as STATE shows it is read wrong: a column, a line, a header, a total line or a "
    "kind the program reads is missing or wrong), offered (the sheet holds what the program reads but no option of "
    "these questions names it), operation (the program's operation, or a step of it, has no option), or nothing. "
    "note: one short sentence on what is lacking, empty when nothing is.")


def taught_schema(questions: dict) -> dict:
    """The teacher's answer: one option of each closed question, what the options lack, a note."""
    return {"type": "object", "additionalProperties": False, "required": ["answers", "lacking", "note"],
            "properties": {"answers": {"type": "object", "additionalProperties": False, "required": sorted(questions),
                                       "properties": {name: {"type": "string", "enum": list(question["criteria"])}
                                                      for name, question in sorted(questions.items())}},
                           "lacking": {"type": "string", "enum": list(LACKING)},
                           "note": {"type": "string"}}}


def taught_prompt(body: dict, item) -> str:
    lines = [f"QUESTION: {item.question}", "", body["input"], "",
             "PROGRAM (computes the right answer from the workbook file):", item.program.strip(), "",
             f"RIGHT ANSWER: {item.answer}", "", "CLOSED QUESTIONS:"]
    for name, question in sorted(body["questions"].items()):
        lines.append(f"[{name}] {question['instructions']}")
        lines.extend(f"  {key}: {text}" for key, text in question["criteria"].items())
    return "\n".join(lines)


def taught_send(body: dict, item) -> dict:
    """The teacher's answer to one Decisions body: Claude Opus 5.5 at its default effort, held to taught_schema."""
    import anthropic
    global _ANTHROPIC
    with _ANTHROPIC_LOCK:
        if _ANTHROPIC is None:
            workspace = os.environ.get("ANTHROPIC_WORKSPACE_ID")
            _ANTHROPIC = anthropic.Anthropic(max_retries=6, timeout=600.0,
                                             default_headers={"anthropic-workspace-id": workspace} if workspace else None)
    try:
        response = _ANTHROPIC.messages.create(
            model=OPUS_MODEL, max_tokens=16000, system=TAUGHT_SYSTEM,
            messages=[{"role": "user", "content": taught_prompt(body, item)}],
            output_config={"format": {"type": "json_schema", "schema": taught_schema(body["questions"])}})
    except anthropic.APIError as error:
        raise llm.LLMUnavailable(f"teacher call failed ({type(error).__name__}: {str(error)[:120]})") from None
    if response.stop_reason == "refusal":
        raise llm.LLMUnavailable("teacher declined")
    answer = json.loads("".join(block.text for block in response.content if block.type == "text"))
    return {**answer, "usage": {"promptTokenCount": response.usage.input_tokens, "candidatesTokenCount": response.usage.output_tokens}}


TAUGHT_P = 0.98     # the probability a teacher's option is given; its question's other options share the rest


class Taught:
    """engine.llm's Decisions transport answered by the teacher (taught_send) for the question begun (``begin``): each
    answer kept by the body and the program's hash, so a rerun replays it. ``notes`` are what the teacher said the
    question's calls lack."""

    def __init__(self, ledger: Ledger, batch: str):
        self.ledger, self.item, self.said = ledger, None, []
        self.store = eval_sets.CallStore(PUBLIC / "calls" / TAUGHT, batch)

    def begin(self, item) -> None:
        if not item.program:
            raise ValueError(f"{item.id} has no gold program for a teacher")
        self.item, self.said = item, []

    def notes(self) -> list[dict]:
        return list(self.said)

    def __call__(self, payload: bytes) -> dict:
        body = json.loads(payload)
        digest = hashlib.sha256(b"\0".join((payload, self.item.program.encode("utf-8"), self.item.answer.encode("utf-8"),
                                             OPUS_MODEL.encode("utf-8"), TAUGHT_SYSTEM.encode("utf-8")))).hexdigest()
        held = self.store.get(digest)
        if held is None:
            self.ledger.check()
            held = taught_send(body, self.item)
            usage = held.get("usage") or {}
            self.ledger.add(TAUGHT, int(usage.get("promptTokenCount") or 0), int(usage.get("candidatesTokenCount") or 0))
            self.store.keep(digest, held)
        self.said.append({"questions": sorted(body["questions"]), "lacking": held["lacking"], "note": held["note"]})
        answers = {}
        for name, question in body["questions"].items():
            options = list(question["criteria"])
            chosen = held["answers"].get(name)
            rest = (1.0 - TAUGHT_P) / max(1, len(options) - 1)
            answers[name] = {"probabilities": {option: TAUGHT_P if option == chosen else rest for option in options}}
        return {"answers": answers, "tokens": 0}


def recorded_key(payload: bytes) -> str:
    """The key a written model's answer is kept under: the retry's body as it was before its prompt held the
    answer-format rule (engine/retry.py ANSWER_FIRST). The benchmark's runs of 2026-11-22 to 2026-11-27 were keyed by
    that body and added the rule's text to what they sent, so the request a model sees is the same and its recorded
    answers stay the answers to it."""
    from engine.retry import ANSWER_FIRST

    body = json.loads(payload.decode("utf-8"))
    part = body["systemInstruction"]["parts"][0]
    if not part["text"].endswith(" " + ANSWER_FIRST):
        raise ValueError("the retry's prompt no longer ends with its answer-format rule: the written models' recorded answers are keyed by it")
    part["text"] = part["text"][: -len(" " + ANSWER_FIRST)]
    return llm.decision_hash(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _query_parts(payload: bytes) -> tuple[str, list[tuple[str, str]]]:
    body = json.loads(payload.decode("utf-8"))
    system = "".join(part.get("text", "") for part in body["systemInstruction"]["parts"])
    turns = [(content.get("role") or "user", "".join(part.get("text", "") for part in content["parts"])) for content in body["contents"]]
    return system, turns


def neon_send(payload: bytes) -> dict:
    """Gemini 4 Neon at its default thinking (no thinkingConfig), the format line added, room for its thinking."""
    body = json.loads(payload.decode("utf-8"))
    body.pop("model", None)
    system, _ = _query_parts(payload)
    body["systemInstruction"] = {"parts": [{"text": system}]}
    body["generationConfig"].pop("thinkingConfig", None)
    body["generationConfig"]["maxOutputTokens"] = 65536
    result = llm._post_developer(llm.QUERY_ENDPOINT.format(model=NEON_MODEL), json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 600.0, 4, "Benchmark query")
    try:
        parts = result["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        raise llm.LLMUnavailable(f"Neon gave no answer ({(result.get('candidates') or [{}])[0].get('finishReason')})") from None
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    return {"text": text, "usage": result.get("usageMetadata") or {}}


_ANTHROPIC = None
_ANTHROPIC_LOCK = threading.Lock()


def _claude_send(model: str, name: str, payload: bytes) -> dict:
    """A Claude model at its default effort (Opus 5.5: medium, Fable 5.2: high; thinking is always on), the answer held
    to the retry's JSON schema by structured outputs, the format line added. No refusal fallback: a fallback model's
    answer is not the model's."""
    import anthropic
    global _ANTHROPIC
    with _ANTHROPIC_LOCK:
        if _ANTHROPIC is None:
            # An organization key names its workspace on each request (ANTHROPIC_WORKSPACE_ID).
            workspace = os.environ.get("ANTHROPIC_WORKSPACE_ID")
            _ANTHROPIC = anthropic.Anthropic(max_retries=6, timeout=600.0,
                                             default_headers={"anthropic-workspace-id": workspace} if workspace else None)
    system, turns = _query_parts(payload)
    schema = dict(llm.QUERY_SCHEMA, additionalProperties=False)
    try:
        response = _ANTHROPIC.messages.create(
            model=model, max_tokens=16000, system=system,
            messages=[{"role": "assistant" if role == "model" else "user", "content": text} for role, text in turns],
            output_config={"format": {"type": "json_schema", "schema": schema}})
    except anthropic.APIError as error:
        raise llm.LLMUnavailable(f"{name} call failed ({type(error).__name__}: {str(error)[:120]})") from None
    if response.stop_reason == "refusal":
        raise llm.LLMUnavailable(f"{name} declined")
    text = "".join(block.text for block in response.content if block.type == "text")
    return {"text": text, "stop_reason": response.stop_reason,
            "usage": {"promptTokenCount": response.usage.input_tokens, "candidatesTokenCount": response.usage.output_tokens}}


def opus_send(payload: bytes) -> dict:
    return _claude_send(OPUS_MODEL, "Opus", payload)


def fable_send(payload: bytes) -> dict:
    return _claude_send(FABLE_MODEL, "Fable", payload)


def sonnet_send(payload: bytes) -> dict:
    return _claude_send(SONNET_MODEL, "Sonnet", payload)


def haiku_send(payload: bytes) -> dict:
    return _claude_send(HAIKU_MODEL, "Haiku", payload)


# A model that answers (owner, 2026-11-30: "ask for the answer instead of SQL", the black box beside the interpretable
# engine): the question's whole tables in the prompt as CSV, the answer back as a list of values, no query. A request
# estimated past the context the models take (READ_TOKENS, at READ_CHARS_PER_TOKEN) is not sent: outcome "too long".
READ_SYSTEM = (
    "You answer a person's question about their spreadsheet. The tables below are the tabs of one workbook, in its "
    "order, each as CSV under its first line; the first is the tab in view. Read the data and answer the question "
    "exactly: compute every count, sum, average or ranking over all the rows it concerns. Return the answer only: one "
    "value for a single answer, one value per item for a list, numbers without units or thousands separators, a "
    "yes-or-no question as True or False.")
READ_SCHEMA = {"type": "object", "properties": {"answer": {"type": "array", "items": {"type": "string"},
                                                           "description": "the answer: one value, or one value per item of a list"}},
               "required": ["answer"]}
# Our messy set's keys grade a row's label beside its figure (regress/messy_cases.py: groups, money by currency, pairs):
# there the answer is a table, one row per item, its label first and its figure after it (READ_ROWS_SYSTEM).
READ_ROWS_SYSTEM = READ_SYSTEM.replace(
    "Return the answer only: one value for a single answer, one value per item for a list,",
    "Return the answer only, as rows: one row holding one value for a single answer, one row per item for a list, and for "
    "a figure per group (or per currency) one row per group holding its label, then its figure;")
READ_ROWS_SCHEMA = {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}},
                                                              "description": "the answer's rows, each a list of cells"}},
                    "required": ["rows"]}
READ_ROWS_SETS = ("messy",)
READ_TOKENS, READ_CHARS_PER_TOKEN = 900_000, 3.5


def read_tables_text(tables: list[dict]) -> str:
    import csv
    import io
    parts = []
    for table in tables:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(table["columns"])
        writer.writerows([["" if cell is None else cell for cell in row] for row in table["rows"]])
        parts.append(f"Table \"{table['name']}\" ({len(table['rows'])} rows):\n{buffer.getvalue()}")
    return "\n".join(parts)


def read_payload(question: str, tables_text: str, rows: bool = False) -> bytes:
    """The body a reading model is sent, as the key its answer is kept under: the instruction, the tables, the question;
    ``rows``: the answer a table (READ_ROWS_SYSTEM)."""
    body = {"system": READ_ROWS_SYSTEM if rows else READ_SYSTEM, "tables": tables_text, "question": question}
    if rows:
        body["rows"] = True
    return json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _read_schema(body: dict) -> dict:
    return READ_ROWS_SCHEMA if body.get("rows") else READ_SCHEMA


def _strict(schema):
    """The schema with every object closed, as Claude's structured outputs take it."""
    if isinstance(schema, dict):
        out = {key: _strict(value) for key, value in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    return schema


def neon_read_send(payload: bytes) -> dict:
    """Gemini 4 Neon at its default thinking, the tables first (the implicit cache serves a table's later questions)."""
    body = json.loads(payload.decode("utf-8"))
    request = {"systemInstruction": {"parts": [{"text": body["system"]}]},
               "contents": [{"role": "user", "parts": [{"text": body["tables"]}, {"text": "Question: " + body["question"]}]}],
               "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": _read_schema(body), "maxOutputTokens": 65536}}
    result = llm._post_developer(llm.QUERY_ENDPOINT.format(model=NEON_MODEL), json.dumps(request, ensure_ascii=False).encode("utf-8"),
                                 900.0, 4, "Benchmark read")
    try:
        parts = result["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        raise llm.LLMUnavailable(f"Neon gave no answer ({(result.get('candidates') or [{}])[0].get('finishReason')})") from None
    usage = result.get("usageMetadata") or {}
    cached = int(usage.get("cachedContentTokenCount") or 0)
    return {"text": "".join(part.get("text", "") for part in parts if not part.get("thought")),
            "usage": {"promptTokenCount": int(usage.get("promptTokenCount") or 0) - 0.9 * cached,
                      "candidatesTokenCount": usage.get("candidatesTokenCount") or 0, "thoughtsTokenCount": usage.get("thoughtsTokenCount") or 0,
                      "cachedContentTokenCount": cached}}


def _claude_read_send(model: str, name: str, payload: bytes) -> dict:
    """A Claude model at its default effort, the tables a cached block (a table's later questions read it from the
    cache: written at 1.25 and read at 0.05 of the input price), the answer held to its schema by structured outputs."""
    import anthropic
    global _ANTHROPIC
    with _ANTHROPIC_LOCK:
        if _ANTHROPIC is None:
            workspace = os.environ.get("ANTHROPIC_WORKSPACE_ID")
            _ANTHROPIC = anthropic.Anthropic(max_retries=6, timeout=900.0,
                                             default_headers={"anthropic-workspace-id": workspace} if workspace else None)
    body = json.loads(payload.decode("utf-8"))
    try:
        response = _ANTHROPIC.messages.create(
            model=model, max_tokens=16000, system=body["system"],
            messages=[{"role": "user", "content": [{"type": "text", "text": body["tables"], "cache_control": {"type": "ephemeral"}},
                                                   {"type": "text", "text": "Question: " + body["question"]}]}],
            output_config={"format": {"type": "json_schema", "schema": _strict(_read_schema(body))}})
    except anthropic.BadRequestError as error:
        if "too long" in str(error).lower() or "context" in str(error).lower():
            return {"text": "", "too_long": True, "usage": {}}
        raise llm.LLMUnavailable(f"{name} call failed ({type(error).__name__}: {str(error)[:120]})") from None
    except anthropic.APIError as error:
        raise llm.LLMUnavailable(f"{name} call failed ({type(error).__name__}: {str(error)[:120]})") from None
    if response.stop_reason == "refusal":
        raise llm.LLMUnavailable(f"{name} declined")
    usage = response.usage
    effective = usage.input_tokens + 1.25 * (usage.cache_creation_input_tokens or 0) + 0.05 * (usage.cache_read_input_tokens or 0)
    return {"text": "".join(block.text for block in response.content if block.type == "text"), "stop_reason": response.stop_reason,
            "usage": {"promptTokenCount": effective, "candidatesTokenCount": usage.output_tokens}}


def opus_read_send(payload: bytes) -> dict:
    return _claude_read_send(OPUS_MODEL, "Opus", payload)


def fable_read_send(payload: bytes) -> dict:
    return _claude_read_send(FABLE_MODEL, "Fable", payload)


def sonnet_read_send(payload: bytes) -> dict:
    return _claude_read_send(SONNET_MODEL, "Sonnet", payload)


def haiku_read_send(payload: bytes) -> dict:
    return _claude_read_send(HAIKU_MODEL, "Haiku", payload)


# ---------------------------------------------------------------------------------------------------------- the sets
def sample(name: str) -> dict:
    return json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def new_sample(name: str, size: int, seed: int) -> dict:
    """A fresh seeded sample of WikiTableQuestions test ids, every committed sample's ids left out. hitab-judge, drawn
    once with no seed: every HiTab dev question on a table that holds no question of the committed HiTab dev samples."""
    target = SAMPLES / f"{name}.json"
    if target.exists():
        raise SystemExit(f"{target} exists: a sample is drawn once")
    if name == "hitab-judge":
        held = sorted(path.stem for path in SAMPLES.glob("hitab-dev*.json"))
        read = {key for other in held for key in sample(other)["ids"]}
        dev = eval_sets.hitab("dev")
        tables = {item.book for item in dev if item.id in read}
        ids = sorted(item.id for item in dev if item.book not in tables)
        record = {"set": name, "from": len(dev), "exclude": held, "rule": "every dev question on a table none of the excluded samples' questions is on",
                  "tables": len({item.book for item in dev if item.id in set(ids)}), "ids": ids}
        target.write_text(json.dumps(record, indent=0) + "\n", encoding="utf-8", newline="\n")
        return record
    held = sorted(path.stem for path in SAMPLES.glob("wtq-*.json"))
    exclude = {key for other in held for key in sample(other)["ids"]}
    ids = eval_sets.wtq_test_sample(size, seed, exclude)
    record = {"set": name, "seed": seed, "from": len(eval_sets.wtq_test_ids()) - len(exclude), "exclude": held, "ids": ids}
    target.write_text(json.dumps(record, indent=0) + "\n", encoding="utf-8", newline="\n")
    return record


def refused_books(items) -> dict[str, str]:
    """The books whose upload the engine refuses, with what it says: each book's table sent as its CSV text through the
    engine's own checks (run_dev_decisions.sent_tables), the limits every client enforces. Until 2026-12-10 a set read
    rows, columns and cells alone and missed the 8,000,000 characters a table may hold: DataBench test's TripAdvisor
    reviews (20,000 rows, 29 questions) were counted within the upload limit, and the DataBench gate set's 10 books the
    engine refuses (106 of its 368 questions) were answered."""
    import regress.run_dev_decisions as dev
    first: dict[str, object] = {}
    for item in items:
        first.setdefault(item.book, item)
    refused = {}
    for book, item in sorted(first.items()):
        try:
            dev.tables_of(item, "csv")
        except dev.UploadRefused as error:
            refused[book] = str(error)
    return refused


def items_of(name: str, size: int | None, skip: int) -> tuple[list, dict, dict]:
    """(items, the books the product refuses with what it says (refused_books), each item's SQUALL query) of a set."""
    if name == "databench-test":
        items = eval_sets.databench("test")
        return items, refused_books(items), {}
    if name in ("databench-train", "databench-unread"):
        import random
        items = sorted((item for item in eval_sets.databench("train", max_rows=60000) if item.label == "gold"), key=lambda item: item.id)
        random.Random(DATABENCH_TRAIN_SEED).shuffle(items)
        if name == "databench-unread":     # every question after the find set's 400: a gate set, whole
            chosen = sorted(items[DATABENCH_TRAIN:], key=lambda item: (item.book, item.id))
        else:
            chosen = sorted(items[skip:skip + (size or DATABENCH_TRAIN)], key=lambda item: (item.book, item.id))
        return chosen, refused_books(chosen), {}
    if name in ("wtq-train", "wtq-train-open"):
        items, sql = eval_sets.wtq_train(size or 600, skip, annotated=name == "wtq-train")
        return items, {}, sql
    if name in DEV_SAMPLES:
        import regress.run_dev_decisions as dev
        return dev.items_of(DEV_SAMPLES[name], None), {}, {}
    if name in ("hitab-test", "hitab-dev", "hitab-judge"):
        return eval_sets.hitab("test" if name == "hitab-test" else "dev", sample(name)["ids"]), {}, {}
    if name.startswith("wtq-"):
        return eval_sets.wtq_test(sample(name)["ids"]), {}, {}
    if name in OWN_SETS:
        import regress.run_dev_decisions as dev
        return dev.items_of(name, None), {}, {}
    raise SystemExit(f"unknown set {name}")


def own_upload(item) -> str | None:
    """How a client sends the workbook of a question of our own sets (OWN_SETS, FROZEN_UPLOADS), or None for a public
    set's question."""
    return next((upload for prefix, upload in (*OWN_SETS.values(), *FROZEN_UPLOADS.items()) if item.id.startswith(prefix)), None)


def item_payloads(group, read=None):
    """Each question of one workbook with the tables a client sends with it (raw_tables) and None, or None and the error
    that refused them. A question of our own sets carries its own payload: under the sidebar's, its own tab in view
    first, as the engine reads it (until 2026-12-08 a model alone read every question on its workbook's first
    question's payload, so a question on a later tab could be missing its tab: the 2026-12-08 review). A public set's
    questions share their workbook's one table."""
    read = read or raw_tables
    held = {}
    for item in group:
        key = item.id if own_upload(item) is not None else item.book
        if key not in held:
            try:
                held[key] = (read(item), None)
            except Exception as error:     # a workbook the clients refuse (a worksheet over their limits): no model reads it
                held[key] = (None, error)
        yield (item, *held[key])


def raw_tables(item) -> list[dict]:
    """The question's table as its dataset ships it, one SQL table: a DataBench dataset's all.parquet named by its tab,
    or a WikiTableQuestions csv named "table"; a blank header is "column N", a repeated one "name (2)". A workbook of
    our own sets (OWN_SETS): the tables a client sends for it, one per worksheet."""
    import csv
    own = own_upload(item)
    if own is not None:     # a workbook of ours: its worksheets as a client sends them, each one table under its first line
        import regress.run_dev_decisions as dev
        return [{"name": table["name"], "columns": table["columns"], "rows": table["rows"]} for table in dev.tables_of(item, own)]
    if item.id.startswith("ht/"):     # a HiTab table as its tab: the title on its first line over the table's cells
        grid = eval_sets._hitab_grid(item.book)
        return [{"name": "table", "columns": [str(cell) if cell != "" else f"column {at + 1}" for at, cell in enumerate(grid["rows"][0])],
                 "rows": grid["rows"][1:]}]
    if item.id.startswith("db/"):
        import pandas as pd
        frame = pd.read_parquet(eval_sets._databench_root() / item.book / "all.parquet")
        name = re.sub(r"^\d+_", "", item.book).replace("_", " ")
        header = [str(column) for column in frame.columns]
        rows = [[eval_sets._databench_cell(value) for value in record] for record in frame.itertuples(index=False, name=None)]
    else:
        with open(eval_sets._wtq_root() / item.book, encoding="utf-8") as source:
            lines = [[eval_sets._wtq_typed(cell) for cell in row] for row in csv.reader(source, escapechar="\\", doublequote=False)]
        name, header, rows = "table", [str(cell) for cell in lines[0]], lines[1:]
    columns, seen = [], set()
    for at, column in enumerate(header):
        base = column.strip() or f"column {at + 1}"
        label, n = base, 2
        while label.lower() in seen:
            label, n = f"{base} ({n})", n + 1
        seen.add(label.lower())
        columns.append(label)
    return [{"name": name, "columns": columns, "rows": rows}]


def _infra(error) -> bool:
    """A provider's failure (an HTTP error or a timeout after its retries), not the model's answer: the row is kept but
    not counted as done, so the next run asks again."""
    return bool(error) and " call failed" in str(error)


def _first(rows, at: int = 3) -> list:
    return [[str(cell)[:60] for cell in row[:4]] for row in list(rows)[:at]]


def _stage_fields(selection, shown, listed_right) -> dict:
    """What the stage map (--stages) reads of a selection beyond its grade: the choice's probability of the shown
    listing and of the likeliest right one, that listing's read-as line, both programs' coordinates
    (engine/program/language.py coordinates), and each compiled table's lines and columns (name, kind, source column)."""
    from engine.program.language import coordinates
    probabilities = selection.probabilities or {}

    def chance(at):
        return round(float(probabilities.get(f"r{at:02d}", 0.0)), 4)

    right = [at for at, flag in enumerate(listed_right) if flag]
    best = max(right, key=lambda at: (chance(at), -at)) if right else None
    out = {"none_p": round(float(probabilities.get("none", 0.0)), 4)}
    if shown is not None:
        out.update(shown_at=shown, shown_p=chance(shown), shown_coordinates=list(coordinates(selection.programs[shown])))
    if best is not None:
        out.update(right_at=best, right_p=chance(best), right_read_as=selection.pool[best].evidence[0],
                   right_coordinates=list(coordinates(selection.programs[best])))
    if selection.catalog is not None:
        out["tables"] = [{"id": table.id, "lines": sum(table.is_data), "printed": len(table.lines) - sum(table.is_data),
                          "columns": [[column.name[:40], column.kind, column.col] for column in table.columns]}
                         for table in selection.catalog.tables]
    return out


# ------------------------------------------------------------------------------------------------------------- runs
def run_engine(system: str, items, limits, sql, sink, done, ledger: Ledger, batch: str, threads: int, deep: bool = False, decisions: bool = False) -> None:
    """The engine (or the engine as served, prereasoner, or taught) on each question. deep: each question no listed
    answer gets right is decoded deep (regress/run_dev_decisions.py deep_search), its record the stage map's evidence.
    decisions: each record keeps the decision on every list the choice was asked on, as a dev record does (FIND)."""
    import regress.run_dev_decisions as dev
    from engine.prepared import scratch_database
    from engine.program.answer import ERRED
    from engine.tables import LIKELY_WRONG, TableQuery, level_of

    eval_sets.use_vector_source(threads)
    teacher = Taught(ledger, batch) if system == TAUGHT else None
    llm.DECISIONS_TRANSPORT = teacher or Decisions(ledger, batch)
    if system == "prereasoner":
        llm.QUERY_TRANSPORT = Recorded("retry", ledger, llm.QUERY_TRANSPORT, batch)
    planner = TableQuery()
    book, tables, request = None, None, contextlib.ExitStack()
    started, count = time.time(), 0
    observed = dev.Observed()
    with request, (observed if deep else contextlib.nullcontext()):
        for item in items:
            if item.id in done or ledger.stopped:
                continue
            clock = time.perf_counter()
            row = {"id": item.id, "book": item.book, "question": item.question}
            if item.id in sql:
                row["squall"] = sql[item.id]
            if item.book in limits:
                row.update(kind="refused", refused=f"over the product's upload limit ({limits[item.book]})", engine=False, served=False, listed=0, listed_right=[])
            else:
                try:
                    if item.book != book:
                        book, tables = None, None
                        request.close()
                        tables = dev.tables_of(item)
                        request.enter_context(scratch_database())
                        book = item.book
                    if teacher is not None:
                        teacher.begin(item)
                    observed.clear()
                    selection = planner.select_query(item.question, tables)
                    shown = selection.selected if selection.selected is not None else selection.erred
                    # the pick as a served request gives it (dev.served_answer): graded so where it is another answer than the choice read
                    rows, stands = dev.served_answer(selection, shown) if shown is not None else ((), None)
                    kind = dev.kind_of(selection)
                    right = dev.graded(item, rows)
                    row.update(kind=kind, level=level_of(selection), engine=right, served=right, confidence=selection.confidence, answer=_first(rows), as_served=stands,
                               listed=len(selection.rows), listed_right=[bool(dev.graded(item, selection.answer(at))) for at in range(len(selection.rows))],
                               read_as=selection.pool[shown].evidence[0] if shown is not None else "")
                    row.update(_stage_fields(selection, shown, row["listed_right"]))
                    if decisions:
                        row.update(pick=shown, list=selection.listing, decided=dev.decided_rows(item, selection), stood=dev.stood_row(selection))
                    if deep and not right and not any(row["listed_right"]):
                        catalog = observed.tables.catalog if observed.tables is not None else selection.catalog
                        row["deep"] = dev.deep_search(observed, lambda one, item=item, catalog=catalog: bool(dev.graded(item, dev.presented(one, catalog))))
                    if teacher is not None:
                        row["taught"] = teacher.notes()
                    if system == "prereasoner" and kind == ERRED:
                        retried = dev.retry_row(planner, item, selection)
                        row["retry"] = retried
                        row["served"] = retried["outcome"] == "right" or (retried["outcome"] == "failed" and right)
                        row["infra"] = row.get("infra", False) or _infra(retried.get("error"))
                    elif system == "prereasoner" and row["level"] == LIKELY_WRONG:
                        # the Retry a likely-wrong answer offers, clicked: what the person holds after it
                        clicked = dev.retry_row(planner, item, selection)
                        row["click"] = clicked
                        row["clicked"] = clicked["outcome"] == "right" or (clicked["outcome"] == "failed" and right)
                        row["infra"] = row.get("infra", False) or _infra(clicked.get("error"))
                except BudgetStop:
                    break
                except Exception as error:
                    book, tables = None, None
                    request.close()
                    row.update(kind="error", engine=False, served=False, listed=0, listed_right=[],
                               error=f"{type(error).__name__}: {str(error)[:200]}", infra=_infra(error))
            row["seconds"] = round(time.perf_counter() - clock, 2)
            sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            count += 1
            if count % 50 == 0:
                print(f"{system} {count} done, {round(time.time() - started)}s, spend ${ledger.total():.2f}", flush=True)


def run_frontier(system: str, items, sink, done, ledger: Ledger, batch: str, threads: int) -> None:
    import regress.run_dev_decisions as dev
    from engine.retry import retry
    from engine.tables import TableQuery

    llm.QUERY_TRANSPORT = Recorded(system, ledger, {"neon": neon_send, "opus": opus_send, "fable": fable_send, "sonnet": sonnet_send, "haiku": haiku_send}[system], batch,
                                   key=recorded_key)
    guard = TableQuery().guard
    started, count, lock = time.time(), [0], threading.Lock()

    def one(item, tables):
        clock = time.perf_counter()
        retried = retry(item.question, tables, guard)
        outcome = ("right" if dev.graded(item, retried.rows) else "wrong") if retried.answered else (
            "unanswerable" if not retried.answerable else "failed")
        return {"id": item.id, "book": item.book, "question": item.question, "outcome": outcome, "right": outcome == "right",
                "sql": retried.sql, "reason": retried.reason, "error": retried.error, "answer": _first(retried.rows),
                "infra": _infra(retried.error), "seconds": round(time.perf_counter() - clock, 2)}

    def keep(item, future) -> None:
        try:
            row = future.result()
        except BudgetStop:
            return
        except Exception as error:
            row = {"id": item.id, "book": item.book, "question": item.question, "outcome": "failed", "right": False,
                   "error": f"{type(error).__name__}: {str(error)[:200]}"}
        if ledger.stopped and row.get("outcome") == "failed":
            return
        with lock:
            sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            count[0] += 1
            if count[0] % 25 == 0:
                print(f"{system} {count[0]} done, {round(time.time() - started)}s, spend ${ledger.total():.2f}", flush=True)

    groups: dict[str, list] = {}
    for item in items:
        if item.id not in done:
            groups.setdefault(item.book, []).append(item)
    pending = []
    with ThreadPoolExecutor(threads) as pool:
        for group in groups.values():
            if ledger.stopped:
                break
            for item, tables, error in item_payloads(group):
                if error is not None:
                    sink.write(json.dumps({"id": item.id, "book": item.book, "question": item.question, "outcome": "refused", "right": False,
                                           "error": f"{type(error).__name__}: {str(error)[:200]}"}, ensure_ascii=False) + "\n")
                    sink.flush()
                    continue
                pending.append((item, pool.submit(one, item, tables)))
                while len(pending) > threads * 3:
                    keep(*pending.pop(0))
        while pending:
            keep(*pending.pop(0))


def run_reader(system: str, items, sink, done, ledger: Ledger, batch: str, threads: int, rows: bool = False) -> None:
    """A model reads each question's whole tables and answers (READERS): a workbook's questions one after another, so its
    tables are served from the provider's cache, the workbooks in parallel. The answer's values are its rows, graded
    as the engine's are."""
    import regress.run_dev_decisions as dev

    transport = Recorded(system, ledger, {"neon-answer": neon_read_send, "opus-answer": opus_read_send, "fable-answer": fable_read_send,
                                    "sonnet-answer": sonnet_read_send, "haiku-answer": haiku_read_send}[system], batch)
    started, count, lock = time.time(), [0], threading.Lock()

    def write(row: dict) -> None:
        with lock:
            sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            count[0] += 1
            if count[0] % 25 == 0:
                print(f"{system} {count[0]} done, {round(time.time() - started)}s, spend ${ledger.total():.2f}", flush=True)

    def group(items_of_book) -> None:
        texts = {}
        for item, tables, error in item_payloads(items_of_book):
            if ledger.stopped:
                return
            if error is not None:     # a workbook the clients refuse: no model reads it
                write({"id": item.id, "book": item.book, "question": item.question, "outcome": "refused", "right": False,
                       "error": f"{type(error).__name__}: {str(error)[:200]}"})
                continue
            if id(tables) not in texts:
                texts[id(tables)] = (tables, read_tables_text(tables))
            text = texts[id(tables)][1]
            estimate = round(len(text) / READ_CHARS_PER_TOKEN)
            clock = time.perf_counter()
            row = {"id": item.id, "book": item.book, "question": item.question, "estimated_tokens": estimate}
            if estimate > READ_TOKENS:
                row.update(outcome="too long", right=False)
            else:
                try:
                    answer = transport(read_payload(item.question, text, rows))
                    if answer.get("too_long"):
                        row.update(outcome="too long", right=False)
                    else:
                        held = json.loads(answer["text"] or "{}")
                        cells = ([[str(cell) for cell in line] for line in held.get("rows") or []] if rows else
                                 [[str(value)] for value in held.get("answer") or []])
                        right = dev.graded(item, cells)
                        row.update(outcome="right" if right else "wrong", right=right, answer=cells[:20])
                except BudgetStop:
                    return
                except Exception as error:
                    row.update(outcome="failed", right=False, error=f"{type(error).__name__}: {str(error)[:200]}", infra=_infra(error))
            row["seconds"] = round(time.perf_counter() - clock, 2)
            write(row)

    groups: dict[str, list] = {}
    for item in items:
        if item.id not in done:
            groups.setdefault(item.book, []).append(item)
    with ThreadPoolExecutor(threads) as pool:
        for future in [pool.submit(group, held) for held in groups.values()]:
            future.result()


def order_read(items, field: str, transport) -> list:
    """The questions whose order call (engine/program/closed.py order_record) holds an option of its question ``field``
    likelier than neither (line_order: the first or the last lines; series_figure: a median or a standard deviation):
    the questions a change to what that question offers can touch. The call is the selection's own, replayed where
    ``transport`` holds its answer and asked where not."""
    from engine.named.names import NONE
    from engine.program.closed import order_record
    out = []
    for item in items:
        answer = transport(llm.decisions_payload(*order_record(item.question)))
        read = ((answer.get("answers") or {}).get(field) or {}).get("probabilities") or {}
        if read and max((p for key, p in read.items() if key != NONE), default=0.0) > read.get(NONE, 0.0):
            out.append(item)
    return out


# ---------------------------------------------------------------------------------------------------------- reading
def records(run: str, name: str, system: str) -> dict:
    """A run's records of a set and system: the working copy, else the committed one. Both runners write a file that
    holds each question once (``main`` rewrites it on --resume): a file repeating an id is no run's, and is refused
    (read by its last row, an error row before it vanished; the 2026-12-15 review)."""
    for path, opener in _record_paths(run, name, system):
        if path.exists():
            with opener(path, "rt", encoding="utf-8") as source:
                return _once(list(map(json.loads, filter(str.strip, source))), path)
    raise SystemExit(f"no records of {run}/{name}/{system}")


def _record_paths(run: str, name: str, system: str) -> tuple:
    return (WORK / run / name / f"{system}.jsonl", open), (PUBLIC / "records" / run / name / f"{system}.jsonl.gz", gzip.open)


def _once(rows: list[dict], path) -> dict:
    held = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise SystemExit(f"{path} holds a record with no id")
        if row["id"] in held:
            raise SystemExit(f"{path} repeats a question's record: a run writes each question once")
        held[row["id"]] = row
    return held


def verdict(row: dict, system: str) -> bool:
    return bool(row["right"] if system in FRONTIER or system in READERS else row["served"] if system == "prereasoner" else row["engine"])


def wilson(right: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = right / n
    centre, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(100 * (centre - half), 1), round(100 * (centre + half), 1)


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact binomial p of wins against losses (ties left out)."""
    n, k = wins + losses, min(wins, losses)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def engine_records(run: str, name: str) -> dict:
    """The engine's own answers of a run: its engine records, else its served ones, which hold the engine's answer
    (``engine``) and its mark (``kind``, ``level``) beside what the retry served. An engine file that is refused is
    refused: the served file is read only where the run wrote no engine file."""
    held = any(path.exists() for path, _opener in _record_paths(run, name, "engine"))
    return records(run, name, "engine" if held else "prereasoner")


def compare(run_a: str, run_b: str, name: str, system: str) -> dict:
    """Right and built (some listed answer right) in each run, wins and losses of b against a, the marks of each, and
    for a run whose records hold the four levels (engine/tables.py level_of; since 2026-11-27) how many answers carry
    each and how many of those are right. With the engine system a run that was served is read for the engine's own
    answers (engine_records), so a release's served run compares with the engine alone before it."""
    a, b = ((engine_records(run, name) if system == "engine" else records(run, name, system)) for run in (run_a, run_b))
    ids = sorted(set(a) & set(b))
    out = {"questions": len(ids)}
    for label, held in ((run_a, a), (run_b, b)):
        marks = collections.Counter((held[i].get("kind"), verdict(held[i], system)) for i in ids)
        levels = collections.Counter((held[i]["level"], bool(held[i].get("engine"))) for i in ids if held[i].get("level"))
        out[label] = {"right": sum(verdict(held[i], system) for i in ids), "built": sum(any(held[i].get("listed_right") or []) for i in ids),
                      "unmarked right": marks[("answered", True)], "unmarked wrong": marks[("answered", False)],
                      "warned right": marks[("warned", True)], "warned wrong": marks[("warned", False)],
                      "erred": marks[("erred", True)] + marks[("erred", False)], "erred right": marks[("erred", True)], "refused": marks[("refused", False)],
                      "errors": marks[("error", False)], "answered": len(ids) - marks[("refused", False)] - marks[("error", False)],
                      "the engine's answers by level": {level: {"answers": levels[(level, True)] + levels[(level, False)], "right": levels[(level, True)]}
                                                        for level in sorted({level for level, _right in levels})}}
    wins = sum(verdict(b[i], system) and not verdict(a[i], system) for i in ids)
    losses = sum(verdict(a[i], system) and not verdict(b[i], system) for i in ids)
    out.update(wins=wins, losses=losses, sign_test_p=round(sign_test(wins, losses), 4))
    # the answers the second run gives unmarked that the first did not (it warned of them, retried them, refused or
    # failed their workbook), and how many of those are wrong: a change that adds answers is weighed on the answers it
    # adds, which the totals hide (2026-12-25: of 1,164 dev answers served unmarked, the 24 added since launch were
    # wrong 6 times, the 1,140 before them 38 times)
    added = [i for i in ids if b[i].get("kind") == "answered" and a[i].get("kind") != "answered"]
    out["added"] = [len(added), sum(not verdict(b[i], system) for i in added)]
    if system in ("engine", "prereasoner"):     # paired: each question's first stage in a, then in b
        out["stage transitions"] = dict(sorted(collections.Counter(f"{row_stage(a[i])[0]} -> {row_stage(b[i])[0]}" for i in ids).items()))
    return out


def engine_hash(root: Path = eval_sets.REPO) -> str:
    """sha256 of what the engine reads as a checkout runs it: its files (tracked and untracked, ignored ones left out)
    and the bytes of each data file its weights manifest pins, as the folder the engine loads them from holds them
    (PREREASONER_DATA_DIR, else the checkout's engine/data; engine/config.py DATA_DIR). The manifest's hashes alone are
    not the files: on 2026-12-06 main's engine/data held word vectors the manifest does not pin."""
    import subprocess
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "engine"], cwd=root, capture_output=True, text=True, check=True).stdout
    digest = hashlib.sha256()
    for name in sorted(filter(None, names.splitlines())):
        path = root / name
        if path.is_file():
            digest.update(name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    manifest = root / "engine" / "data" / "weights_manifest.json"
    if manifest.exists():
        data = Path(os.environ.get("PREREASONER_DATA_DIR") or manifest.parent)
        pins = json.loads(manifest.read_text(encoding="utf-8"))
        files = fingerprint_paths({name: data / name for name in pins.get("files", {})})
        if data.resolve() != manifest.parent.resolve():
            # The checkout's files above cover the committed heads in engine/data; a data folder elsewhere is what the
            # engine loads, so a head whose bytes there differ counts too. A byte-identical copy keeps the stamp.
            heads = pins.get("committed_artifacts", {})
            packaged = fingerprint_paths({name: manifest.parent / name for name in heads})
            runtime = fingerprint_paths({name: data / name for name in heads})
            files.update((name, value) for name, value in runtime.items() if value != packaged[name])
        for name, value in sorted(files.items()):
            digest.update(name.encode("utf-8") + b"\0" + (value or "absent").encode("ascii") + b"\0")
    return digest.hexdigest()


STAMP = "stamp.json"     # beside a run's records: what its grades depend on, as it was when the run began (stamp_now)

# What a run's grades depend on beside the engine's own files, each part's files by pattern from the repository's root.
# A grade read after one of them changed is another measurement: on 2026-12-24 the DataBench reader was fixed
# (7126487b), and a base graded before it beside a candidate graded after it read 2 won, 1 lost where the engine's
# change was 0 won, 1 lost (the measurement review of 2026-12-25, F3). The engine's hash covered engine/ alone.
MEASURED = {
    "grader": ("regress/answers.py", "regress/eval_sets.py", "regress/databench_compare.py", "regress/wtq_evaluator.py", "regress/messy_cases.py",
               "regress/sets/*/scripts/common.py", "regress/sets/fresh_dev/accepted.json"),
    "loaders": ("regress/run_public.py", "regress/run_dev_decisions.py", "regress/run_frozen.py", "regress/run_messy.py", "regress/messy_workbooks.py",
                "regress/live_schema.py"),
    "importer": ("regress/upload_sheets.js", "tests/workbook_fixture.js", "web/public/lib/xlsx-worker.js", "web/public/lib/upload-limits.js",
                 "web/public/lib/number-format.js", "web/public/lib/workbook-import.js", "web/public/vendor/xlsx-*.js", "sheets-addon/Code.js"),
    "set files": ("regress/sets/sources.json", "regress/sets/public/samples/*.json", "regress/sets/fresh_*/manifest.json",
                  "regress/sets/fresh_*/questions.jsonl", "regress/sets/fresh_*/verification.json"),
}
MEASURE = ("measure", "settings")     # the fields of a stamp two runs must share to be compared (same_measure)
# The engine's files the graders take a cell for a number with (regress/answers.py: a cell is a number where the
# sheet's own reader reads it as one). They are the engine's, so a base and a candidate may read a number otherwise,
# and a grade then moves with the reading and not with the answer: a gate's record says whether its sides read
# numbers alike (gate, NUMBERS_READ). The hash is of the files, so it also moves where no reading does.
NUMBER_READING = ("engine/sheet/grid.py", "engine/sheet/values.py")
NUMBERS_READ = "numbers read"
# The packages a workbook's cells are loaded and read with, an answer's query is run through and its rows are graded
# with, each by its installed version (settings): numpy 2 writes a list cell otherwise than the locks' 1.26.4
# (eval_sets._databench_cell), pandas reads a day, and SQLAlchemy hands the rows of a query (engine/program/execute.py).
PACKAGES = ("numpy", "openpyxl", "pandas", "pyarrow", "sqlalchemy")


def _files_hash(root: Path, patterns) -> str:
    """sha256 of the files the patterns name from ``root``, each by its path and its bytes, a line ending read as LF (a
    Windows checkout and a Linux one of one commit hash alike)."""
    digest = hashlib.sha256()
    for path in sorted({path for pattern in patterns for path in root.glob(pattern) if path.is_file()}):
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def measure(root: Path = eval_sets.REPO) -> dict:
    """{part of MEASURED: the hash of its files as the checkout holds them} (_files_hash)."""
    return {part: _files_hash(root, patterns) for part, patterns in MEASURED.items()}


def settings() -> dict:
    """The settings an answer depends on (engine/config.py, from the environment or a .env): the vector source and its
    width, the Decisions model, the retry's model, the execution mode, the SQLite the programs run on (a SQLite before
    3.43 sums otherwise; regress/run_dev_decisions.py COMPENSATED_SUM), the interpreter by its minor version
    (production's is Python 3.11; a sum of floats and the digits a float prints follow the interpreter) and each of
    PACKAGES by its installed version, None where it is not installed. Until the review of bf5aed31 a side read on
    Python 3.14 and one read on 3.11 were compared as one measurement."""
    import sqlite3
    import sys
    from importlib import metadata

    from engine import config
    held = {"VECTORS": config.VECTORS, "VECTORS_DIMENSIONS": config.VECTORS_DIMENSIONS, "DECISIONS_MODEL": config.DECISIONS_MODEL,
            "QUERY_MODEL": config.QUERY_MODEL, "DETERMINISTIC_EXECUTION_MODE": config.deterministic_execution_mode(),
            "sqlite": sqlite3.sqlite_version, "python": f"{sys.version_info.major}.{sys.version_info.minor}"}
    for package in PACKAGES:
        try:
            held[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            held[package] = None
    return held


def stamp_now(root: Path = eval_sets.REPO) -> dict:
    """What a run measured now reads with: the engine (engine_hash), every part its grades depend on beside it
    (measure) and the settings (settings), with the engine's own reading of a number, which the graders share
    (NUMBER_READING), the commit and whether tracked files differ from it."""
    import subprocess
    return {"engine_hash": engine_hash(root), "measure": measure(root), "settings": settings(), NUMBERS_READ: _files_hash(root, NUMBER_READING),
            "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip(),
            "dirty": bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, capture_output=True, text=True).stdout.strip())}


def differing(a: dict | None, b: dict | None) -> list[str]:
    """The names of what two stamps differ in, of the engine and of every part and setting a grade depends on; a stamp
    that names no measure (a run from before 2026-12-25, or none) differs in all of it."""
    if not a or not b or any(field not in a or field not in b for field in MEASURE):
        return ["no stamp of what was measured"]
    out = [] if a.get("engine_hash") == b.get("engine_hash") else ["engine"]
    for field in MEASURE:
        out += [name for name in sorted({*a[field], *b[field]}) if a[field].get(name) != b[field].get(name)]
    return out


def same_measure(a: dict | None, b: dict | None) -> list[str]:
    """What two stamps differ in beside the engine (differing): empty where their grades can be compared."""
    return [name for name in differing(a, b) if name != "engine"]


def stamp_run(folder: Path, root: Path = eval_sets.REPO) -> dict:
    """Write (or confirm) the stamp of a run measured in ``folder``: the engine and the measure as they are loaded now.
    A run resumed on other files than it began on is refused: its records would mix two engines, or two graders."""
    now = stamp_now(root)
    path = folder / STAMP
    if path.exists():
        held = json.loads(path.read_text(encoding="utf-8"))
        moved = differing(held, now)
        if moved:
            raise SystemExit(f"{folder} was begun on other files than these ({', '.join(moved)}): measure it under a new run name")
        return held
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return now


def confirm_stamp(folder: Path, root: Path = eval_sets.REPO) -> None:
    """At a run's end: the engine and the measure are still the ones it began on (no file edited, no weights promoted
    under it)."""
    moved = differing(json.loads((folder / STAMP).read_text(encoding="utf-8")), stamp_now(root))
    if moved:
        raise SystemExit(f"{folder}: what it measures with changed while it ran ({', '.join(moved)}); its records mix two measurements")


def held_stamp(folder: Path) -> dict | None:
    """The stamp a run's folder holds, or None."""
    path = folder / STAMP
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def run_stamp(folder: Path) -> str | None:
    held = held_stamp(folder)
    return held["engine_hash"] if held else None


def set_stamp(run: str, name: str) -> dict | None:
    """The stamp of a run's read of a set: the working copy's, else the one kept with its committed records (keep)."""
    return held_stamp(WORK / run / name) or held_stamp(PUBLIC / "records" / run / name)


# What a served record's first and final are (regress/run_dev_decisions.py served_outcome, failure): a record holding
# anything else is no served read's.
SERVED_OUTCOMES = frozenset({"answer", "asked", "parts", "error", "refused"})
# What an engine record's kind is (run_engine: regress/run_dev_decisions.py kind_of, a refusal, an error).
ENGINE_KINDS = frozenset({"answered", "warned", "erred", "refused", "error"})


def judge_counts(base: Path, candidate: Path, expected: set[str]) -> dict:
    """Round three's judge half read twice through the served entry (regress/run_frozen.py --set judge --upload): the
    engine's first answers right in each, wins and losses of the candidate, the first answers given unmarked (a
    correct mark) and wrong, and the right ones warned of or retried at once. Counts alone, from each read's progress file: the ids are matched, never printed. Each read
    must hold every question of the half (``expected``) once, and no other, each with a served outcome."""
    from engine.tables import LIKELY_CORRECT, LIKELY_WRONG, VERY_LIKELY_CORRECT, VERY_LIKELY_WRONG
    import regress.run_dev_decisions as dev

    def rows(path: Path) -> dict:
        return _once(list(map(json.loads, filter(str.strip, path.read_text(encoding="utf-8").splitlines()))), path)

    def unmarked_wrong(row: dict) -> bool:
        return row.get("first") == "answer" and row.get("level") in (LIKELY_CORRECT, VERY_LIKELY_CORRECT) and not row.get("first_right")

    a, b = rows(base), rows(candidate)
    for path, read in ((base, a), (candidate, b)):
        if set(read) != expected:
            raise SystemExit(f"{path} reads {len(set(read) & expected)} of the judge half's {len(expected)} questions "
                             f"and {len(set(read) - expected)} others: read it whole")
        if any(row.get("first") not in SERVED_OUTCOMES or row.get("final", "answer") not in SERVED_OUTCOMES
               or not isinstance(row.get("first_right"), bool) or not isinstance(row.get("final_right"), bool) for row in read.values()):
            raise SystemExit(f"{path} holds a record with no served outcome")
        # A request the engine never answered is the run's, not the engine's answer: a refused database connection (the
        # shared knowledgebase allows 50; two reads at once ran past it) errs whichever change is read. Counted as a
        # loss, it decided verdicts: on 2026-12-13 every judge-half loss of the tie order (3), the rate fix (1) and the
        # base reread against itself (12) was one, and re-asked, each read was the base's exactly.
        erred = sum(dev.unmeasured(row) for row in read.values())
        if erred:
            raise SystemExit(f"{path} holds {erred} questions the engine never answered: ask them again "
                             "(python -m regress.run_frozen --set judge --upload --tag TAG --resume) before judging")
    ids = sorted(expected)

    def unmarked(row: dict) -> bool:
        return row.get("first") == "answer" and row.get("level") in (LIKELY_CORRECT, VERY_LIKELY_CORRECT)

    def right_at(row: dict, level: str) -> bool:
        return row.get("first") == "answer" and row.get("level") == level and bool(row.get("first_right"))

    added = [i for i in ids if unmarked(b[i]) and not unmarked(a[i])]     # given unmarked by the candidate alone (compare's ``added``)
    return {"questions": len(ids), "read": [len(a), len(b)], "right": [sum(bool(a[i]["first_right"]) for i in ids), sum(bool(b[i]["first_right"]) for i in ids)],
            "unmarked": [sum(unmarked(a[i]) for i in ids), sum(unmarked(b[i]) for i in ids)],
            "added": [len(added), sum(not b[i]["first_right"] for i in added)],
            "right warned": [sum(right_at(read[i], LIKELY_WRONG) for i in ids) for read in (a, b)],
            "right retried": [sum(right_at(read[i], VERY_LIKELY_WRONG) for i in ids) for read in (a, b)],
            "served right": [sum(bool(a[i]["final_right"]) for i in ids), sum(bool(b[i]["final_right"]) for i in ids)],
            "wins": sum(bool(b[i]["first_right"]) and not a[i]["first_right"] for i in ids),
            "losses": sum(bool(a[i]["first_right"]) and not b[i]["first_right"] for i in ids),
            "unmarked wrong": [sum(unmarked_wrong(a[i]) for i in ids), sum(unmarked_wrong(b[i]) for i in ids)],
            "answered": [sum(a[i].get("first") == "answer" for i in ids), sum(b[i].get("first") == "answer" for i in ids)],
            "errors": [0, 0]}


BESIDE = ("right warned", "right retried")     # each gate set's right first answers warned of, and retried at once: [base, candidate]


def gate_verdict(sets: dict) -> dict:
    """The keep rule over the gate's counts (each set: questions, expected, wins, losses, unmarked wrong and answered
    [base, candidate]): kept when every set was read whole by both, the candidate's unmarked wrong answers are no larger
    a share of the questions it answers (owner, 2026-12-14: "use a rate"; as a count, refusing a file scored better than
    answering it: 46 questions newly read gave 31 right and were rejected for 9 wrong), and it either moves no first
    answer or wins more than it loses; the share is compared as it stands, since asked afresh the gate's three sets moved
    no answer and no mark (2026-12-14): the only noise is in the bodies a change alters, which its wins against its
    losses weigh. An accuracy gain when, kept, it wins more than it loses at
    p < GATE_P. A change that moves answers both ways and wins no more than it loses is churn and is not kept (review of
    2026-12-06: a rule that won 2 and lost 2 had been kept). What production serves after the owed retry is reported
    beside it (``served right``, the sets that hold it), never decided on: the retry is not repeatable. So are the four
    counts of the first answers on each side (``four counts``: right and wrong with no warning, right but warned of,
    right but retried at once): the rule counts the wrong answers given with no warning, and a change to the mark can
    lower that count by warning of right answers or sending them to their retry, which takes their place unasked
    (2026-12-28: kept, with the right answers retried at once on the never-read questions gone from 19 to 46)."""
    def count(value) -> bool:
        return type(value) is int and value >= 0

    for name, held in sets.items():
        # the rate needs each side's answered questions, and an error is no answer the rate can weigh: an unmarked wrong
        # answer that became an error left both the wrong answers and the answered ones (1 of 10 -> 0 of 9: kept, with
        # no answer won; the 2026-12-15 review). A set's errors are asked again, as the judge half's are, before judging.
        if "answered" not in held or "errors" not in held:
            raise SystemExit(f"the gate set {name} holds no count of its answered questions or its errors: read it again")
        pairs, single = ("answered", "errors", "unmarked wrong"), ("questions", "expected", "wins", "losses")
        if (not all(isinstance(held.get(key), list) and len(held[key]) == 2 and all(map(count, held[key])) for key in pairs)
                or not all(count(held.get(key)) for key in single)):
            raise SystemExit(f"the gate set {name} holds a count that is no whole number of none or more")
        if any(held["errors"]):
            raise SystemExit(f"the gate set {name} holds errors {held['errors']} (base, candidate): ask them again "
                             "(python -m regress.run_public --run RUN --set SET --redo-errors) before judging")
        if held["expected"] == 0 or held["questions"] > held["expected"] or held["wins"] + held["losses"] > held["questions"] \
                or any(answered > held["questions"] or wrong > answered for answered, wrong in zip(held["answered"], held["unmarked wrong"])):
            raise SystemExit(f"the gate set {name}'s counts do not add up: {held}")
        for key in ("unmarked", "added", *BESIDE):     # a record from before 2026-12-25 holds none of them
            if key in held and not (isinstance(held[key], list) and len(held[key]) == 2 and all(map(count, held[key]))):
                raise SystemExit(f"the gate set {name} holds a count that is no whole number of none or more")
        if all(key in held for key in ("unmarked", *BESIDE)) and any(sum(held[key][side] for key in ("unmarked", *BESIDE)) > held["answered"][side] for side in (0, 1)):
            raise SystemExit(f"the gate set {name}'s counts do not add up: {held}")
        if "added" in held and (held["added"][1] > held["added"][0] or held["added"][0] > held["answered"][1]
                                or held["added"][1] > held["unmarked wrong"][1]):
            raise SystemExit(f"the gate set {name}'s counts do not add up: {held}")
        if "unmarked" in held and any(wrong > given or given > answered for wrong, given, answered in zip(held["unmarked wrong"], held["unmarked"], held["answered"])):
            raise SystemExit(f"the gate set {name}'s counts do not add up: {held}")
    whole = all(held["questions"] == held["expected"] for held in sets.values())
    wins, losses = sum(held["wins"] for held in sets.values()), sum(held["losses"] for held in sets.values())
    before, after = sum(held["unmarked wrong"][0] for held in sets.values()), sum(held["unmarked wrong"][1] for held in sets.values())
    answered = [sum(held["answered"][side] for held in sets.values()) for side in (0, 1)]     # neither refused nor erred
    if not all(answered):     # a side that answers nothing has no rate: 0 of 0 was kept against 1 of 10
        raise SystemExit(f"a side of the gate answers no question ({answered[0]}, {answered[1]}: base, candidate): no rate to weigh")
    p = sign_test(wins, losses)
    kept = whole and after * answered[0] <= before * answered[1] and (wins > losses or wins + losses == 0)
    verdict = "an accuracy gain" if kept and wins > losses and p < GATE_P else "kept, no accuracy gain claimed" if kept else "not kept"
    served = [held["served right"] for held in sets.values() if "served right" in held]
    out = {"wins": wins, "losses": losses, "sign_test_p": round(p, 4), "unmarked wrong": [before, after], "answered": answered,
           "unmarked wrong share": [round(before / answered[0], 4) if answered[0] else 0.0, round(after / answered[1], 4) if answered[1] else 0.0],
           "served right": [sum(pair[0] for pair in served), sum(pair[1] for pair in served)], "every set whole": whole, "verdict": verdict}
    if all(key in held for held in sets.values() for key in ("unmarked", *BESIDE)):
        given, (warned, retried) = [sum(held["unmarked"][side] for held in sets.values()) for side in (0, 1)], ([sum(held[key][side] for held in sets.values()) for side in (0, 1)] for key in BESIDE)
        out["four counts"] = {"right unwarned": [given[0] - before, given[1] - after], "wrong unwarned": [before, after], "right warned": warned, "right retried": retried}
    if all("added" in held and "unmarked" in held for held in sets.values()):
        # beside the total, never decided on: the answers the candidate gives unmarked that the base did not, how many of
        # them are wrong, and the same of the unmarked answers both give. A change that adds answers wrong one time in
        # four moves a total of a thousand answers by a few; its own answers show it.
        given = [sum(held["unmarked"][side] for held in sets.values()) for side in (0, 1)]
        added = [sum(held["added"][at] for held in sets.values()) for at in (0, 1)]
        earlier = [given[1] - added[0], after - added[1]]
        out.update({"unmarked": given, "added": {"answers": added[0], "unmarked wrong": added[1],
                                                 "share": round(added[1] / added[0], 4) if added[0] else None},
                    "the candidate's other unmarked answers": {"answers": earlier[0], "unmarked wrong": earlier[1],
                                                               "share": round(earlier[1] / earlier[0], 4) if earlier[0] else None}})
    return out


def judge_reads(judge) -> list[Path]:
    """The two reads of the judge half a gate names: each a progress file, or the tag of a regress/run_frozen.py read."""
    import regress.run_dev_decisions as dev
    return [Path(tag) if Path(tag).suffix == ".jsonl" else dev.ROOT / "regress" / "results" / "frozen" / tag / "progress.jsonl" for tag in judge]


def gate_sets(base: str, candidate: str, judge) -> dict:
    """Each gate set's counts of a candidate against its base, from their records: the GATE sets (compare, engine
    alone) and the judge half (judge_counts). Counts alone: no question, answer or id. The record holds them (gate),
    and a keep counts them again from the very runs the record names (check_gate)."""
    sets = {}
    for name in GATE:
        # each side reads exactly the set's questions, each once with a known kind and its first answer graded: compare
        # intersects the sides, so an id outside the set, a substitute for one, or an error on an id the other side lacks
        # was never counted (the 2026-12-15 review)
        expected = {item.id for item in items_of(name, None, 0)[0]}
        for run in (base, candidate):
            read = engine_records(run, name)
            if set(read) != expected:
                raise SystemExit(f"{run}/{name} reads {len(set(read) & expected)} of the set's {len(expected)} questions "
                                 f"and {len(set(read) - expected)} others: read it whole")
            if any(row.get("kind") not in ENGINE_KINDS or not isinstance(row.get("engine"), bool) for row in read.values()):
                raise SystemExit(f"{run}/{name} holds a record of no known kind, or with no graded first answer")
        held = compare(base, candidate, name, "engine")
        sets[name] = {"questions": held["questions"], "expected": len(expected),
                      "right": [held[base]["right"], held[candidate]["right"]], "wins": held["wins"], "losses": held["losses"],
                      "unmarked wrong": [held[base]["unmarked wrong"], held[candidate]["unmarked wrong"]],
                      "unmarked": [held[run]["unmarked right"] + held[run]["unmarked wrong"] for run in (base, candidate)],
                      "added": held["added"],
                      "right warned": [held[base]["warned right"], held[candidate]["warned right"]],
                      "right retried": [held[base]["erred right"], held[candidate]["erred right"]],
                      "answered": [held[base]["answered"], held[candidate]["answered"]], "errors": [held[base]["errors"], held[candidate]["errors"]]}
    judged = {item.id for item in eval_sets.fresh_judge()}
    sets["judge half"] = {**judge_counts(*judge_reads(judge), judged), "expected": len(judged)}
    return sets


def gate_stamps(base: str, candidate: str, judge) -> dict:
    """{side: the one stamp its runs share}: each side's reads of the GATE sets and of the judge half, each stamped as
    it began (stamp_run). A side whose runs differ in the engine, or in any part or setting a grade depends on, mixes
    two measurements; so does a side with a run that carries no such stamp (one from before 2026-12-25): its recorded
    calls replay, so it is read again."""
    reads = judge_reads(judge)
    out = {}
    for side, run, read in (("base", base, reads[0]), ("candidate", candidate, reads[1])):
        held = {**{name: set_stamp(run, name) for name in GATE}, "judge half": held_stamp(read.parent)}
        first = next(iter(held.values()))
        for name, stamp in held.items():
            moved = differing(first, stamp)
            if moved:
                raise SystemExit(f"the {side}'s read of {name} was measured otherwise than its other reads ({', '.join(moved)}): "
                                 "read it again under a new run name (a run's recorded calls replay)")
        out[side] = first
    return out


LOOKS = "looks.jsonl"     # in GATES: one line per engine a gate was judged on against a base (looks)


def looks(base_engine: str, engine: str, candidate: str, date: str) -> int:
    """How many engines the gate's never-read sets have been judged on against the base engine, this one counted: the
    ledger (GATES/LOOKS) gains this candidate's line if it holds none for its engine, and the count is of the lines
    naming this base. The gate's sign test and its unmarked-wrong rate are of one look: on the night of 2026-12-23 one
    batch was read four times while it was reshaped from 15 won, 13 lost to 8 won, 5 lost, and the verdict turned on
    one answer in 1,896 (the measurement review of 2026-12-25, F6)."""
    path = GATES / LOOKS
    held = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []
    if not any(row["base_engine_hash"] == base_engine and row["engine_hash"] == engine for row in held):
        held.append({"date": date, "base_engine_hash": base_engine, "engine_hash": engine, "candidate": candidate})
        GATES.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in held), encoding="utf-8", newline="\n")
    return len({row["engine_hash"] for row in held if row["base_engine_hash"] == base_engine})


def gate(base: str, candidate: str, judge: tuple[str, str], owner: str | None = None) -> dict:
    """The keep rule's record of a candidate against its base: each GATE set's counts and the judge half's
    (gate_sets), the verdict, and what each side was measured with (gate_stamps): the two sides must share every part
    and setting a grade depends on (same_measure), so no grade is paired with one another grader gave. Written to
    regress/sets/gates/<date>-<candidate>.json. Counts alone: no question, answer or id. ``looks``: how many engines
    these sets have been judged on against this base, this one counted; above one, the sign test's p is of the last of
    several looks and is not corrected for them. ``owner``: the owner's own words keeping a change the rule does not
    (2026-12-23: "Ship the batch", of forms that raised made-up questions over the training tables from 81.5% to 88.5%
    right and read not kept by one unmarked wrong answer in 1,480). The verdict stays the rule's; the record says whose
    word kept it (``kept by``), and check_gate keeps on that."""
    import datetime

    sets = gate_sets(base, candidate, judge)
    stamps = gate_stamps(base, candidate, judge)
    moved = same_measure(stamps["base"], stamps["candidate"])
    if moved:
        raise SystemExit(f"the base and the candidate were measured otherwise ({', '.join(moved)}): a grade of one is not "
                         "compared with a grade of the other. Read the base again with these files (its recorded calls replay)")
    measured = stamps["candidate"]
    record = {"date": datetime.date.today().isoformat(), "base": base, "candidate": candidate, "judge": list(judge),
              "commit": measured.get("commit"), "dirty": measured.get("dirty"), "engine_hash": measured["engine_hash"],
              "base_engine_hash": stamps["base"]["engine_hash"], "measure": measured["measure"], "settings": measured["settings"],
              "sets": sets, **gate_verdict(sets)}
    # the graders take a cell for a number as their side's engine reads one (regress/answers.py): where the two
    # engines' readers are not the same files, a win or a loss may be the reading's and not the answer's
    read = [stamp.get(NUMBERS_READ) for stamp in (stamps["base"], measured)]
    record[NUMBERS_READ] = ("not known: a side's stamp does not name the engine's reading of a number" if None in read else
                            "alike on both sides" if read[0] == read[1] else
                            "otherwise on each side: the engine's reading of a number, which the graders share, differs between "
                            "the base and the candidate, so a grade may have moved with the reading and not with the answer")
    if record[NUMBERS_READ] != "alike on both sides":
        print(f"numbers read {record[NUMBERS_READ]}", flush=True)
    record["looks"] = looks(record["base_engine_hash"], record["engine_hash"], candidate, record["date"])
    if owner and owner.strip():
        record[KEPT_BY] = f"the owner's word, {record['date']}: {owner.strip()}"
    GATES.mkdir(parents=True, exist_ok=True)
    target = GATES / f"{record['date']}-{candidate}.json"
    target.write_bytes((json.dumps(record, indent=1) + "\n").encode("utf-8"))
    print(f"-> {target}", flush=True)
    return record


KEPT_BY = "kept by"


def check_gate(path: Path | None, root: Path = eval_sets.REPO, kept: dict | None = None) -> dict:
    """Refuse to keep a reference on a measurement no gate kept, committed or not. ``kept``: what the reference was
    last kept on (its kept.json: the engine's hash with the measure and the settings). Kept on these very files and
    settings, there is nothing to judge. Otherwise the keep needs the record --gate wrote: measured on this engine,
    these graders, loaders, set files and settings; with a verdict that keeps it, or the owner's word; its base the
    engine the reference was kept on; and its counts the ones its runs give, counted again here from the records it
    names, never taken from the record. Before 2026-12-25 the engine's hash alone was compared, so a change to a grader
    kept a reference with no gate, and a record's counts were read as written (a record edited by hand passed).
    Returns what the reference is kept on (stamp_now)."""
    now = stamp_now(root)
    if kept and not differing(kept, now):
        return now
    if path is None:
        moved = ", ".join(differing(kept, now)) if kept else "never kept"
        raise SystemExit(f"the reference was not kept on these files ({moved}): keeping it needs --gate RECORD "
                         "(python -m regress.run_public --gate BASE_RUN CANDIDATE_RUN --judge BASE_TAG CANDIDATE_TAG)")
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    moved = differing(record, now)
    if moved:
        raise SystemExit(f"{path} was measured on other files than these ({', '.join(moved)})")
    by = record.get(KEPT_BY)     # the owner's word over the rule, written by --gate ... --owner; nothing else keeps a "not kept"
    if record.get("verdict") not in ("an accuracy gain", "kept, no accuracy gain claimed") and not (isinstance(by, str) and by.startswith("the owner's word, ")):
        raise SystemExit(f"{path}: {record.get('verdict')}")
    if set(record.get("sets") or ()) != {*GATE, "judge half"}:
        raise SystemExit(f"{path} does not hold every gate set's counts")
    if gate_verdict(record["sets"])["verdict"] != record["verdict"]:     # the verdict its own counts give, not its word
        raise SystemExit(f"{path}: its counts do not give its verdict")
    if kept and "measure" in kept and record.get("base_engine_hash") != kept.get("engine_hash"):
        raise SystemExit(f"{path}'s base is not the engine the reference was kept on: read that engine as the base")
    if not all(isinstance(record.get(key), str) for key in ("base", "candidate")) or len(record.get("judge") or ()) != 2:
        raise SystemExit(f"{path} does not name the runs it counted")
    counted = gate_sets(record["base"], record["candidate"], tuple(record["judge"]))     # refused where a run is not here
    if counted != record["sets"]:
        raise SystemExit(f"{path}'s counts are not the ones its runs give: write the record again (--gate)")
    stamps = gate_stamps(record["base"], record["candidate"], tuple(record["judge"]))
    if differing(stamps["candidate"], now) or same_measure(stamps["base"], now) or stamps["base"]["engine_hash"] != record["base_engine_hash"]:
        raise SystemExit(f"{path}'s runs were not measured on these files: read them again")
    return now


def dev_transitions(pairs) -> dict:
    import regress.run_dev_decisions as dev
    return dev.transitions(pairs)


def row_stage(row: dict) -> tuple[str, str]:
    """An engine record's stages, first and default (regress/run_dev_decisions.py STAGES), from what it holds: its first
    answer, its listed answers' grades, its deep decode (--deep) and the retry its mark owed."""
    import regress.run_dev_decisions as dev
    first_right = None if row.get("kind") in ("error", "refused") else bool(row.get("engine"))
    first = dev.first_stage(first_right, row.get("listed_right"), deep=row.get("deep"))
    final = dev.retried_right(bool(first_right), row["retry"]["outcome"]) if row.get("retry") and first_right is not None else None
    return first[0], dev.default_stage(first, first_right, final)[0]


def summary(run: str) -> dict:
    """Per set: each system's right with its Wilson interval, over all questions and within the upload limit; the
    engine's stages, first and default (row_stage), and the served retry's transitions, owed and offered apart, in
    totals."""
    out = {}
    for folder in sorted({path.parent.name for base in (WORK / run, PUBLIC / "records" / run) if base.exists() for path in base.glob("*/*.jsonl*")}):
        verdicts, refused = {}, set()
        for system in SYSTEMS:
            try:
                held = records(run, folder, system)
            except SystemExit:
                continue
            verdicts[system] = {i: verdict(r, system) for i, r in held.items()}
            refused |= {i for i, r in held.items() if r.get("kind") == "refused"}
            if system == "prereasoner" and any("click" in r for r in held.values()):
                verdicts[CLICKED] = {i: bool(r.get("clicked", r["served"])) for i, r in held.items()}
        if not verdicts:
            continue
        common = set.intersection(*(set(v) for v in verdicts.values()))
        block = {"questions": len(common)}
        for system in ("engine", "prereasoner"):
            try:
                held = records(run, folder, system)
            except SystemExit:
                continue
            block.setdefault("stages", {})[system] = {field: dict(collections.Counter(row_stage(row)[0 if field == "first" else 1] for key, row in held.items() if key in common))
                                                      for field in ("first", "default")}
            if system == "prereasoner":
                block["retry_owed"] = dev_transitions((bool(row.get("engine")), bool(row["served"])) for key, row in held.items() if key in common and "retry" in row)
                block["retry_offered"] = dev_transitions((bool(row.get("engine")), bool(row["clicked"])) for key, row in held.items() if key in common and "click" in row)
        for scope, ids in (("all", common), ("within the upload limit", common - refused)):
            if ids and (scope == "all" or refused):
                block[scope] = {system: {"right": sum(v[i] for i in ids), "of": len(ids), "percent": round(100 * sum(v[i] for i in ids) / len(ids), 1),
                                         "ci95": wilson(sum(v[i] for i in ids), len(ids))} for system, v in verdicts.items()}
        out[folder] = block
    return out


PART = re.compile(r"\bc\d+_(\w+)")


def families(sql: str) -> list[str]:
    """The constructs a SQUALL query uses: the cell parts it reads (c4_number, c2_year) and its forms."""
    low = " ".join(sql.lower().split())
    out = []
    parts = sorted(set(PART.findall(low)))
    if parts:
        out.append("part:" + "+".join(parts))
    for name, pattern in (("nested", None), ("line position (id)", r"\border by\s+id\b|\bid\s*[<>=]"),
                          ("nth", r"\blimit\s+\d+\s*,|\boffset\b"), ("having", r"\bgroup by\b.*\bhaving\b"),
                          ("group by", r"\bgroup by\b"), ("arithmetic", r"(?<![<>!=(])\s[-+*/]\s(?!\))"), ("abs", r"\babs\s*\("),
                          ("set operation", r"\b(union|intersect|except)\b"), ("in list", r"\bnot in\b|\bin \("), ("count", r"\bcount\s*\(")):
        if (low.count("select") > 1) if pattern is None else re.search(pattern, low):
            out.append(name)
    return out or ["plain"]


def census(run: str, show: str | None = None) -> None:
    rows = records(run, "wtq-train", "engine")
    built = {key for key, row in rows.items() if any(row.get("listed_right") or [])}
    right = sum(bool(row["engine"]) for row in rows.values())
    print(f"wtq-train {run}: {len(rows)} questions, right {right}, built {len(built)}, not built {len(rows) - len(built)}, built not picked {len(built) - right}")
    every, missed = collections.Counter(), collections.Counter()
    for key, row in rows.items():
        for family in families(row.get("squall") or ""):
            every[family] += 1
            missed[family] += key not in built
    print(f"{'family of the SQUALL query':38} questions  not built")
    for family, n in every.most_common():
        if missed[family]:
            print(f"  {family:36} {n:6}  {missed[family]:5} ({100 * missed[family] / n:.1f}%)")
    if show:
        for key, row in rows.items():
            if key not in built and show in families(row.get("squall") or ""):
                print(" ", key, "|", row["question"][:90], "|", (row.get("squall") or "")[:110], "| read:", row.get("read_as", "")[:80])


SQUALL_COLUMN = re.compile(r"\bc(\d+)(?:_(\w+))?\b")
SQUALL_LITERAL = re.compile(r"'((?:[^']|'')*)'")
SQUALL_OPERATIONS = ((r"\bcount \(", "aggregate", "count"), (r"\bsum \(", "aggregate", "sum"), (r"\bavg \(", "aggregate", "avg"),
                     (r"\bmax \(", "aggregate", "max"), (r"\bmin \(", "aggregate", "min"), (r"\bdesc\b", "direction", "highest"),
                     (r"order by [^)]*?(?<!desc)\blimit\b", "direction", "lowest"), (r"\) - \(| - ", "calc_op", "-"),
                     (r"\bcount \( distinct\b", "aggregate", "countd"),
                     (r"\border by id( asc)? limit\b", "order", "first"), (r"\border by id desc limit\b", "order", "last"),
                     (r"\bid = \( select id\b.*\) \+ 1\b", "neighbour", "after"), (r"\bid = \( select id\b.*\) - 1\b", "neighbour", "before"))


def oracle_reading(sql: str, table) -> list[str]:
    """The coordinates SQUALL's query names on a compiled WikiTableQuestions table: each column it reads (c<k> is the
    csv's k-th column; a part of a text column, c<k>_number, its figure columns too) in the measure, shown, key and
    filter slots, each string it compares with as that column's value, and its operations."""
    from engine.program.names import coordinate
    from engine.program.semantics import fold
    low = " ".join(sql.lower().split())
    columns = table.table.columns
    sources = [column for column in columns if column.col >= 0]
    named = set()
    for k, part in SQUALL_COLUMN.findall(low):
        at = int(k) - 1
        if not 0 <= at < len(sources):
            continue
        source = sources[at]
        named.add(source.position)
        if part:
            named.update(column.position for column in columns if column.col < 0 and column.path[:-1] == (source.path or (source.name,)))
    names = [f"{table.id}.{position}" for position in sorted(named)]
    out = [coordinate(slot, name) for name in names for slot in ("measure", "shown", "key", "filter")]
    for literal in SQUALL_LITERAL.findall(low):
        text = literal.replace("''", "'")
        if "%" in text:     # a written query's like pattern: the partial match, anchored as the pattern is
            core = text.strip("%")
            anchor = ("anywhere" if text.startswith("%") and text.endswith("%") else "starts" if text.endswith("%") else "ends")
            if core and "%" not in core:
                out.extend((coordinate("contains", name, fold(core)) if anchor == "anywhere" else coordinate("contains", name, fold(core), anchor))
                           for name in names)
            continue
        out.extend(coordinate("value", name, fold(text)) for name in names)
    from engine.program.semantics import number_text
    for number in re.findall(r"(?:=|!=) (\d+(?:\.\d+)?)(?![\w.'])", low):     # a number a cell is: Equals on a number column
        out.extend(coordinate("value", name, fold(number_text(float(number)))) for name in names)
    out.extend(coordinate(slot, value) for pattern, slot, value in SQUALL_OPERATIONS if re.search(pattern, low))
    top = low.split(" from ", 1)[0]
    form = ("calc" if re.search(r"\) [-+] \(", low) else "rank" if re.search(r"\border by\b.*\blimit\b", low)
            else "agg" if re.search(r"\b(count|sum|avg|max|min) \(", top) else "show")
    out.append(coordinate("form", form))
    if form == "rank":
        out.append(coordinate("entity", "group" if " group by " in low else "line"))
    for operator in (">=", "<=", "!=", ">", "<"):
        if re.search(rf"\s{re.escape(operator)}\s", low):
            out.append(coordinate("comparison", operator))
    for number in re.findall(r"(?<![\w.'])(\d+(?:\.\d+)?)(?![\w.'])", low.split(" where ", 1)[1] if " where " in low else ""):
        from engine.program.semantics import number_text
        out.append(coordinate("number", number_text(float(number))))
    return out


WRITTEN_IDENTIFIER = re.compile(r'"((?:[^"]|"")+)"')
WRITTEN_PARSE = re.compile(r"\b(substr|substring|instr|replace|trim|ltrim|rtrim|length|strftime|julianday|date|cast)\s*\(", re.I)


def squall_form(sql: str, header: list[str]) -> str:
    """A query a model wrote over the raw table (raw_tables: one table, its csv header as column names) in SQUALL's
    form, so oracle_reading, families and the stage map read it as they read SQUALL's: each quoted column name the
    csv's k-th column, c<k>; c<k>_number where the query casts it, c<k>_parsed where it reads it through a function
    that takes a cell apart (a substring, a replace, a date function); every parenthesis spaced, as SQUALL writes them."""
    positions = {name.lower(): at + 1 for at, name in enumerate(header)}
    out, depth_parsing = [], []      # each open parsing function: [its name, the parentheses opened inside it]
    text = re.sub(r"\s+", " ", sql)
    at = 0
    while at < len(text):
        match = WRITTEN_PARSE.match(text, at)
        if match and (at == 0 or not (text[at - 1].isalnum() or text[at - 1] == "_")):
            depth_parsing.append([match.group(1).lower(), 0])
            out.append(match.group(1).lower() + " ( ")
            at = match.end()
            continue
        char = text[at]
        if char == '"':
            end = at + 1
            while end < len(text) and not (text[end] == '"' and text[end + 1:end + 2] != '"'):
                end += 2 if text[end] == '"' else 1
            name = text[at + 1:end].replace('""', '"')
            k = positions.get(name.lower())
            part = "" if not depth_parsing else "_number" if all(name == "cast" for name, _ in depth_parsing) else "_parsed"
            out.append(f"c{k}{part}" if k else "w")
            at = end + 1
            continue
        if char == "'":
            end = at + 1
            while end < len(text) and not (text[end] == "'" and text[end + 1:end + 2] != "'"):
                end += 2 if text[end] == "'" else 1
            out.append(text[at:end + 1])
            at = end + 1
            continue
        if char == "(":
            if depth_parsing:
                depth_parsing[-1][1] += 1
            out.append(" ( ")
        elif char == ")":
            if depth_parsing:
                if depth_parsing[-1][1] == 0:
                    depth_parsing.pop()
                else:
                    depth_parsing[-1][1] -= 1
            out.append(" ) ")
        else:
            out.append(char.lower())
        at += 1
    return " ".join("".join(out).split())


def written_queries(set_name: str, teacher: str | None) -> tuple[list, dict[str, str]]:
    """(the set's items, each question's query in SQUALL's form): SQUALL's own for wtq-train; for a test sample, the
    query the teacher run's model wrote (neon, recorded with its grade) where it was graded right, in SQUALL's form
    (squall_form over the csv's header as raw_tables names it). A question the teacher got wrong has none."""
    if set_name == "wtq-train":
        items, _, sql = items_of("wtq-train", 100000, 0)
        return items, sql
    items, _, _ = items_of(set_name, None, 0)
    if not teacher:
        return items, {}
    taught = records(teacher, set_name, "neon")
    by_id = {item.id: item for item in items}
    out = {}
    for key, row in taught.items():
        if row.get("outcome") == "right" and row.get("sql") and key in by_id:
            out[key] = squall_form(row["sql"], raw_tables(by_id[key])[0]["columns"])
    return items, out


def oracle(run: str, boost: float, limit: int | None, set_name: str = "wtq-train", teacher: str | None = None) -> None:
    """How many of a run's unbuilt questions a reading naming a human-written query's columns, values and operations
    builds (SQUALL's for wtq-train; on a test sample, the teacher run's Neon query where it was right): each one is read
    again with those coordinates raised by ``boost``, decoded and verified, and stopped before the choice (no new API
    call: the reading's calls are recorded). An upper bound on what a better reading reaches; the rest needs language
    the engine lacks, or a compiled table the query's columns do not map onto."""
    import regress.run_dev_decisions as dev
    import engine.program.answer as answer_module
    from engine.prepared import scratch_database
    from engine.program.decoder import Decoder
    from engine.program.scoring import Reading
    from engine.tables import TableQuery

    class Stop(Exception):
        pass

    held = records(run, set_name, "engine")
    targets = {key for key, row in held.items() if not any(row.get("listed_right") or [])}
    items, sql = written_queries(set_name, teacher)       # every question with a query; the run's unbuilt are kept below
    items = [item for item in items if item.id in targets and item.id in sql][:limit]
    llm.DECISIONS_TRANSPORT = dev.Replay(eval_sets.CallStore(), WORK / "oracle_misses")
    state: dict = {}
    real_decode, real_verify = Decoder.decode, answer_module.verify

    def decode(self, reading, *args, **kwargs):
        raised = {name: reading.scores.get(name, 0.0) + boost for name in state["boost"]}
        return real_decode(self, Reading({**reading.scores, **raised}), *args, **kwargs)

    def verify(programs, tables, expected, top):
        state["verified"] = real_verify(programs, tables, expected, top=top)
        raise Stop

    Decoder.decode, answer_module.verify = decode, verify
    planner, reached, mapped, outcome = TableQuery(), 0, 0, collections.Counter()
    sink_path = WORK / run / set_name / "oracle.jsonl"
    sink_path.parent.mkdir(parents=True, exist_ok=True)
    done = {row["id"] for row in map(json.loads, filter(str.strip, sink_path.read_text(encoding="utf-8").splitlines()))} if sink_path.exists() else set()
    try:
        with open(sink_path, "a", encoding="utf-8") as sink:
            for item in items:
                if item.id in done:
                    continue
                tables = dev.tables_of(item)
                catalog = item.load()
                state.update(boost=oracle_reading(sql[item.id], catalog.tables[0]), verified=None)
                mapped += bool(state["boost"])
                with scratch_database():
                    try:
                        planner.select_query(item.question, tables)
                    except Stop:
                        pass
                    except Exception as error:       # a reading call the store lacks: the question is not measured
                        outcome[type(error).__name__] += 1
                        sink.write(json.dumps({"id": item.id, "oracle": "unmeasured", "error": type(error).__name__}) + "\n")
                        continue
                right = any(candidate.result.rows and dev.graded(item, candidate.result.rows) for candidate in state["verified"] or ())
                reached += right
                outcome["built" if right else "still not built"] += 1
                sink.write(json.dumps({"id": item.id, "oracle": "built" if right else "not built", "mapped": bool(state["boost"])}) + "\n")
                sink.flush()
    finally:
        Decoder.decode, answer_module.verify = real_decode, real_verify
    print(f"{run}: {len(items)} unbuilt training questions, {mapped} with SQUALL columns mapped; with SQUALL's reading raised by {boost}: {dict(outcome)}")


# The wtq-train run's stages, named as the one stage map names them (regress/run_dev_decisions.py STAGES), its own
# evidence each stage's detail: the compiled table against the csv SQUALL reads (reading, "sheet: ..."), SQUALL's reading
# (--oracle RUN; reading), a cell's part the compiled table holds as text (reading, "sheet: cell part"), the rest of
# the unbuilt (not built: language or builder, by its SQUALL families), the teacher wrong too (ambiguous gold).
WTQ_STAGE = {"choice": "listed not picked", "table": "reading", "cell part": "reading", "operation": "not built", "teacher wrong": "ambiguous gold"}


def _choice_difference(shown: list[str], right: list[str]) -> str:
    """How the shown listing's reading differs from the likeliest right one, by the first coordinate kind they differ
    in (engine/program/names.py): its form, table, a line pinned by its label, the measure or shown column, a
    condition, a direction, aggregate or calc operator, else something else."""
    a, b = set(shown), set(right)
    differ = {name.split(":", 1)[0] for name in a ^ b}
    for kind, slots in (("form", {"form"}), ("table", {"table"}), ("line pin", {"line"}), ("column read", {"measure", "shown", "key", "peers"}),
                        ("condition", {"filter", "value", "comparison", "number", "period", "conditions", "said"}),
                        ("operation", {"aggregate", "direction", "calc_op", "entity", "size", "row_op"})):
        if differ & slots:
            return kind
    return "other"


def _wtq_shape(book: str) -> tuple[int, int]:
    """(data rows, columns) of a WikiTableQuestions csv as the dataset ships it, its header row aside."""
    import csv
    with open(eval_sets._wtq_root() / book, encoding="utf-8") as source:
        rows = [row for row in csv.reader(source, escapechar="\\", doublequote=False)]
    return max(0, len(rows) - 1), max((len(row) for row in rows), default=0)


def stages(run: str, set_name: str = "wtq-train", teacher: str | None = None) -> dict:
    """The stage map of a wtq-train run (owner's plan, 2026-11-25): each question at the first stage that loses it,
    named as the one stage map names them (WTQ_STAGE: its own evidence is each stage's detail).
    right; choice (a listed answer was right, another was picked); and of the unbuilt: table (the compiled table's data
    lines or columns differ from the csv SQUALL reads: a line or column gained or lost), reading (SQUALL's reading
    builds it: --oracle RUN first), cell part (SQUALL reads a part of a cell, c4_number, c2_year, and the compiled
    table holds that source column as text with no figure of its own), operation (the rest: language the engine lacks,
    or what the decoder does not compose), unmeasured (the oracle could not replay it). On a test sample the query is
    the teacher run's (written_queries); an unbuilt question the teacher got wrong too is "teacher wrong" (a hard
    question, or its gold in doubt). Writes regress/results/public/<run>/<set>/stages.jsonl and returns the counts by
    stage and, within each, by family."""
    rows = records(run, set_name, "engine")
    items, written = written_queries(set_name, teacher)
    taught_rows = records(teacher, set_name, "neon") if teacher else {}
    path = WORK / run / set_name / "oracle.jsonl"
    oracle_of = {row["id"]: row for row in map(json.loads, filter(str.strip, path.read_text(encoding="utf-8").splitlines()))} if path.exists() else {}
    shapes: dict[str, tuple[int, int]] = {}
    loaders = {item.book: item.load for item in items}
    catalogs: dict = {}

    def unread_parts(book: str, parts: set[tuple[int, str]]) -> set[str]:
        """The parts SQUALL reads of source columns the compiled table holds as plain text: no figure column of its own
        (c4_number over "3-1" read as "Score #1"), not a number column, not a date column for a date's part."""
        if book not in catalogs:
            catalogs[book] = loaders[book]()
        table = catalogs[book].tables[0]
        columns = table.table.columns
        sources = [column for column in columns if column.col >= 0]
        out = set()
        for k, part in parts:
            if not 0 < k <= len(sources):
                continue
            source = sources[k - 1]
            figures = [column for column in columns if column.col < 0 and column.path[:-1] == (source.path or (source.name,))]
            dated = table.is_date_column(source.position)
            if figures or (source.kind == "number" and "number" in part) or (dated and part in ("year", "month", "day", "parsed")):
                continue
            out.add(part)
        return out
    import regress.run_dev_decisions as dev
    out, counts, within = [], collections.Counter(), collections.defaultdict(collections.Counter)
    for key, row in sorted(rows.items()):
        sql = written.get(key) or row.get("squall") or ""
        low = " ".join(sql.lower().split())
        built = any(row.get("listed_right") or [])
        tables = row.get("tables") or []
        detail = ""
        if row.get("kind") in ("error", "refused") and not built:
            stage = "unmeasured"
        elif row.get("engine"):
            stage = "right"
        elif built:
            stage, detail = "choice", _choice_difference(row.get("shown_coordinates") or [], row.get("right_coordinates") or [])
        else:
            if row["book"] not in shapes:
                shapes[row["book"]] = _wtq_shape(row["book"])
            data_rows, width = shapes[row["book"]]
            main = tables[0] if tables else {"lines": 0, "printed": 0, "columns": []}
            sources = [column for column in main["columns"] if column[2] is not None and column[2] >= 0]
            used = {int(k) for k, _part in SQUALL_COLUMN.findall(low)}
            oracle_row = oracle_of.get(key, {})
            parts = {(int(k), part) for k, part in SQUALL_COLUMN.findall(low) if part}
            if set_name != "wtq-train" and not sql:
                stage = "teacher wrong"
                theirs = (taught_rows.get(key) or {}).get("answer") or []
                ours = row.get("answer") or []
                detail = ("the same answer as the engine's (the gold in doubt)" if theirs and ours and
                          str(theirs[0][0]).strip().lower().rstrip("0").rstrip(".") == str(ours[0][0]).strip().lower().rstrip("0").rstrip(".")
                          else "another answer")
            elif len(tables) != 1 or main["lines"] + main["printed"] != data_rows or len(sources) != width or (used and max(used) > len(sources)):
                stage, detail = "table", ("tables" if len(tables) != 1 else "lines" if main["lines"] + main["printed"] != data_rows else "columns")
            elif oracle_row.get("oracle") == "built":
                stage = "reading"
            elif oracle_row.get("oracle") in (None, "unmeasured"):
                stage = "unmeasured"
            elif unread := unread_parts(row["book"], parts):
                stage, detail = "cell part", "+".join(sorted(unread))
            else:
                stage = "operation"
        if not detail and stage not in ("right", "unmeasured"):
            detail = ", ".join(families(sql))
        if stage in ("table", "cell part"):
            detail = f"sheet: {stage}" + (f": {detail}" if detail else "")
        elif stage == "reading":
            detail = "SQUALL's reading builds it"
        elif stage == "operation":
            detail = f"language or builder: {detail}"
        stage = WTQ_STAGE.get(stage, stage)
        counts[stage] += 1
        within[stage][detail or "-"] += 1
        out.append({"id": key, "stage": stage, "detail": detail, "question": row["question"], "squall": sql,
                    "read_as": row.get("read_as", ""), "right_read_as": row.get("right_read_as", "")})
    with open(WORK / run / set_name / "stages.jsonl", "w", encoding="utf-8") as sink:
        for row in out:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    total = sum(counts.values())
    print(f"{run}: {total} training questions")
    for stage in dev.STAGES:
        if counts[stage]:
            print(f"  {stage:17} {counts[stage]:5} ({100 * counts[stage] / total:.1f}%)")
            for detail, n in within[stage].most_common(12 if stage != "right" else 0):
                print(f"      {n:5}  {detail[:110]}")
    return {stage: counts[stage] for stage in dev.STAGES if counts[stage]}


def keep(run: str) -> None:
    """The run's working records packed into regress/sets/public/records/<run>/ (no timestamp in the archives)."""
    for path in sorted((WORK / run).glob("*/*.jsonl")):
        target = PUBLIC / "records" / run / path.parent.name / (path.name + ".gz")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as sink:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    sink.write((line + "\n").encode("utf-8"))
        print("kept", target, flush=True)
    for path in sorted((WORK / run).glob(f"*/{STAMP}")):     # what the records were measured with, kept beside them
        target = PUBLIC / "records" / run / path.parent.name / STAMP
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        print("kept", target, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run")
    parser.add_argument("--set")
    parser.add_argument("--system", choices=SYSTEMS, default="engine")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--size", type=int)
    parser.add_argument("--skip", type=int, default=0)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--cap", type=float, default=30.0)
    parser.add_argument("--redo-errors", action="store_true", help="rerun the rows recorded as errors or provider failures")
    parser.add_argument("--squall", help="wtq-train: only the questions whose SQUALL query matches this pattern (one family, for diagnosis)")
    parser.add_argument("--match", help="training sets: only the questions whose text matches this pattern (one family, for diagnosis; never a gate)")
    parser.add_argument("--books", type=Path, help="training sets: only the questions on the workbooks this file lists, one per line (the tables a reading change touches, for diagnosis; never a gate)")
    parser.add_argument("--order-read", nargs="?", const="line_order", metavar="QUESTION", help="only the questions whose order call reads an option of this question of its own (line_order by default: the first or the last lines; series_figure) likelier than neither: the questions a change to it touches, for diagnosis; never a gate")
    parser.add_argument("--ids", type=Path, help="only the questions this file lists, one id per line (a subset another run chose, for its before and after; never a gate)")
    parser.add_argument("--shard", nargs=2, type=int, metavar=("K", "N"), help="the K-th of N parts of the set, by workbook (a workbook's questions stay together): scheduling only; --merge gathers the parts' records into one run")
    parser.add_argument("--new-sample")
    parser.add_argument("--compare", nargs=2, metavar=("RUN_A", "RUN_B"))
    parser.add_argument("--summary")
    parser.add_argument("--gate", nargs=2, metavar=("BASE_RUN", "CANDIDATE_RUN"), help="the keep rule: a candidate's runs of the GATE sets against its base's")
    parser.add_argument("--owner", metavar="WORDS", help="with --gate: the owner's own words keeping a change the rule reads not kept; the record names them")
    parser.add_argument("--judge", nargs=2, metavar=("BASE_TAG", "CANDIDATE_TAG"), help="with --gate: the two reads of round three's judge half (regress/run_frozen.py --tag), or their progress files")
    parser.add_argument("--census")
    parser.add_argument("--show")
    parser.add_argument("--keep", help="pack a run's records into regress/sets/public/records")
    parser.add_argument("--oracle", help="wtq-train: how many of a run's unbuilt questions SQUALL's reading builds")
    parser.add_argument("--stages", help="wtq-train, or a test sample with --teacher: each question of a run at the first stage that loses it (after --oracle RUN), "
                                         "named as regress/run_dev_decisions.py STAGES names them")
    parser.add_argument("--teacher", help="with --oracle or --stages on a test sample: the run whose neon records hold the written queries")
    parser.add_argument("--merge", nargs="+", metavar="RUN", help="with --run and --set: the shards' records of a set gathered into one run")
    parser.add_argument("--boost", type=float, default=4.0)
    parser.add_argument("--deep", action="store_true", help="the engine's runs: each question no listed answer gets right decoded deep, the stage map's evidence (pruned or not built)")
    args = parser.parse_args()
    if args.new_sample:
        record = new_sample(args.new_sample, args.size or 1000, args.seed)
        print(f"{args.new_sample}: {len(record['ids'])} of {record['from']} questions, seed {record.get('seed')}, leaving out {record['exclude']}")
        return 0
    if args.compare:
        print(json.dumps(compare(*args.compare, args.set, args.system), indent=1))
        return 0
    if args.summary:
        print(json.dumps(summary(args.summary), indent=1))
        return 0
    if args.gate:
        if not args.judge:
            parser.error("--gate needs --judge BASE_TAG CANDIDATE_TAG: the judge half is one of the gate's sets")
        record = gate(*args.gate, tuple(args.judge), args.owner)
        print(json.dumps({key: record[key] for key in ("sets", "wins", "losses", "sign_test_p", "looks", "unmarked wrong", "added",
                                                        "the candidate's other unmarked answers", "verdict", KEPT_BY) if key in record}, indent=1))
        return 0
    if args.census:
        census(args.census, args.show)
        return 0
    if args.keep:
        keep(args.keep)
        return 0
    if args.stages:
        if args.set in OWN_SETS:
            parser.error("our own dev sets are staged by the dev replay: python -m regress.run_dev_decisions --stages --taught RUN")
        stages(args.stages, args.set or "wtq-train", args.teacher)
        return 0
    if args.merge:
        target = WORK / args.run / args.set / f"{args.system}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        gathered = {}
        for shard in args.merge:
            gathered.update(records(shard, args.set, args.system))
        with open(target, "w", encoding="utf-8") as sink:
            for key in sorted(gathered):
                sink.write(json.dumps(gathered[key], ensure_ascii=False, default=str) + "\n")
        print(f"{args.run}: {len(gathered)} records of {args.set} / {args.system} from {', '.join(args.merge)}")
        return 0
    if args.oracle:
        oracle(args.oracle, args.boost, args.limit, args.set or "wtq-train", args.teacher)
        return 0
    if not (args.run and args.set):
        parser.error("--run and --set are required")
    ledger = Ledger(args.run, args.cap)
    batch = f"{args.run}-{args.set}-{args.system}-{os.getpid()}"     # run names carry their date
    items, limits, sql = items_of(args.set, args.size, args.skip)
    if args.squall:
        items = [item for item in items if re.search(args.squall, " ".join(sql.get(item.id, "").lower().split()))]
    if args.match:
        if not args.set.startswith(("wtq-train", "databench-train")):
            parser.error("--match reads training questions only")
        items = [item for item in items if re.search(args.match, item.question)]
    if args.books:
        if not args.set.startswith(("wtq-train", "databench-train")):
            parser.error("--books reads training questions only")
        books = {line.strip() for line in args.books.read_text(encoding="utf-8").splitlines() if line.strip()}
        items = [item for item in items if item.book in books]
    if args.order_read or args.ids:
        if args.set.startswith("wtq-fresh") or args.set in GATE:
            parser.error("--order-read and --ids read no fresh sample or gate set: those are read in totals")
    if args.order_read:
        items = order_read(items, args.order_read, Decisions(ledger, f"{args.run}-{args.set}-order-{os.getpid()}"))
    if args.ids:
        listed = {line.strip() for line in args.ids.read_text(encoding="utf-8").splitlines() if line.strip()}
        items = [item for item in items if item.id in listed]
    if args.shard:
        part, parts = args.shard
        books = sorted({item.book for item in items})
        mine = {book for at, book in enumerate(books) if at % parts == part - 1}
        items = [item for item in items if item.book in mine]
    items = items[:args.limit]
    target = WORK / args.run / args.set / f"{args.system}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    held = {}
    if target.exists():
        held = {row["id"]: row for row in map(json.loads, filter(str.strip, target.read_text(encoding="utf-8").splitlines()))}
    done = {key for key, row in held.items() if not row.get("infra") and not (args.redo_errors and row.get("kind") == "error")}
    if len(done) < len(held):     # rows to ask again are dropped, so the file holds each question once
        target.write_text("".join(json.dumps(held[key], ensure_ascii=False, default=str) + "\n" for key in held if key in done), encoding="utf-8", newline="\n")
    print(f"{args.run} {args.set} / {args.system}: {len(items)} questions, {len(done)} already done, refused: {limits or 'none'}; "
          f"spend so far ${ledger.total():.2f} of ${args.cap:g}", flush=True)
    if (args.set in OWN_SETS or args.set in DEV_SAMPLES) and args.system not in (TAUGHT, *FRONTIER, *READERS):
        raise SystemExit(f"{args.set} is served by regress/run_dev_decisions.py --served; here only {', '.join((TAUGHT, *FRONTIER, *READERS))} read it")
    if args.system in ("engine", "prereasoner", TAUGHT):
        stamp_run(target.parent)     # the engine this run reads with, before its first question
    with open(target, "a", encoding="utf-8", newline="\n") as sink:
        if args.system in ("engine", "prereasoner", TAUGHT):
            run_engine(args.system, items, limits, sql, sink, done, ledger, batch, args.threads, deep=args.deep, decisions=args.set in FIND)
        elif args.system in READERS:
            run_reader(args.system, items, sink, done, ledger, batch, args.threads, rows=args.set in READ_ROWS_SETS)
        else:
            run_frontier(args.system, items, sink, done, ledger, batch, args.threads)
    if args.system in ("engine", "prereasoner", TAUGHT):
        confirm_stamp(target.parent)
    print(("STOPPED at the cap; " if ledger.stopped else "") + f"done {args.run} {args.set} {args.system}, spend ${ledger.total():.2f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
