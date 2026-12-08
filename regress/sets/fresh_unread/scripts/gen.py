"""Gemini steps (Vertex AI through google-genai, with the same call settings as the repo's engine/llm.py generate_text:
temperature 0, seed 0, JSON schema reply). The client is built here from the environment so that no .env file is read.
Run from regress/sets/fresh_dev with GOOGLE_CLOUD_PROJECT set:
  python scripts/gen.py generate [ids...]   -> work/gen/<id>.json
  python scripts/gen.py verify   [ids...]   -> work/ver/<id>.json   (needs work/exec1/<id>.json)
Token use of every call is appended to work/usage.jsonl (the second and third rounds' to their own logs). Nothing here
prints prompts, questions or answers."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from sources import aggregate_round, fifth_round, fourth_round, records, second_round, third_round  # noqa: E402

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")


class _LLM:
    """engine/llm.py's synchronous generate_text, without the engine import (engine/config.py loads the repo's .env)."""

    class LLMUnavailable(RuntimeError):
        pass

    _instance = None

    def _client(self):
        if self._instance is None:
            from google import genai
            type(self)._instance = genai.Client(vertexai=True, project=os.environ["GOOGLE_CLOUD_PROJECT"],
                                                location=os.environ.get("GEMINI_LOCATION", "global"))
        return self._instance

    def generate_text(self, *, system, prompt, max_output_tokens, json_schema=None, timeout_seconds=30.0):
        from google.genai import types
        json_mode = ({"response_mime_type": "application/json", "response_json_schema": json_schema}
                     if json_schema is not None else {})
        try:
            response = self._client().models.generate_content(
                model=MODEL, contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system, max_output_tokens=max_output_tokens, temperature=0.0, seed=0,
                    http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)), **json_mode))
            text = response.text
        except Exception as exc:  # noqa: BLE001
            raise self.LLMUnavailable(f"Gemini call failed ({type(exc).__name__})") from exc
        if not text or not text.strip():
            raise self.LLMUnavailable("Gemini returned no text")
        return text


llm = _LLM()

# Assumed list prices (USD per 1M tokens) for the cost estimate: deliberately above Flash-class list prices.
PRICE_IN, PRICE_OUT = 1.00, 6.00
BUDGET_STOP = 9.5     # the owner's cap for this set is $10
SECOND_ROUND_STOP = 5.0   # the second round's own stop (2026-11-29), logged apart
THIRD_ROUND_STOP = 14.0   # the third round's own stop (2026-11-30), logged apart
FOURTH_ROUND_STOP = 11.0   # the fourth round's own stop (2026-12-05; about $9 told the owner for its 40 workbooks), logged apart
FIFTH_ROUND_STOP = 90.0   # the fifth round's own stop (2026-12-08; $55-75 told the owner for about 300 workbooks), logged apart
N_QUESTIONS = 6
USAGE = os.path.join(ROOT, "work", "usage.jsonl")
SECOND_ROUND_USAGE = os.path.join(ROOT, "work", "usage_second_round.jsonl")
THIRD_ROUND_USAGE = os.path.join(ROOT, "work", "usage_third_round.jsonl")
FOURTH_ROUND_USAGE = os.path.join(ROOT, "work", "usage_fourth_round.jsonl")
FIFTH_ROUND_USAGE = os.path.join(ROOT, "work", "usage_fifth_round.jsonl")

_last_usage = {}


def _install_usage_hook():
    models = llm._client().models
    orig = models.generate_content

    def wrapped(*a, **k):
        resp = orig(*a, **k)
        u = getattr(resp, "usage_metadata", None)
        _last_usage.clear()
        if u is not None:
            _last_usage.update(prompt=u.prompt_token_count or 0, output=u.candidates_token_count or 0,
                               thoughts=getattr(u, "thoughts_token_count", 0) or 0,
                               total=u.total_token_count or 0)
        return resp

    models.generate_content = wrapped


def _usage(sid):
    if fifth_round(sid):
        return FIFTH_ROUND_USAGE
    if fourth_round(sid):
        return FOURTH_ROUND_USAGE
    if third_round(sid):
        return THIRD_ROUND_USAGE
    return SECOND_ROUND_USAGE if second_round(sid) else USAGE


def _stop(sid):
    """The spend at which a source's round stops asking."""
    if fifth_round(sid):
        return FIFTH_ROUND_STOP
    if fourth_round(sid):
        return FOURTH_ROUND_STOP
    if third_round(sid):
        return THIRD_ROUND_STOP
    return SECOND_ROUND_STOP if second_round(sid) else BUDGET_STOP


def spent(path=USAGE):
    if not os.path.exists(path):
        return 0.0, 0, 0
    pin = pout = 0
    for line in open(path, encoding="utf-8"):
        r = json.loads(line)
        pin += r.get("prompt", 0)
        pout += r.get("output", 0) + r.get("thoughts", 0)
    return pin / 1e6 * PRICE_IN + pout / 1e6 * PRICE_OUT, pin, pout


def call(step, sid, system, prompt, schema, max_out=32000, timeout=240):
    cost, _, _ = spent(_usage(sid))
    if cost >= _stop(sid):
        raise SystemExit(f"budget stop: estimated ${cost:.2f}")
    for attempt in range(3):
        t0 = time.time()
        try:
            text = llm.generate_text(system=system, prompt=prompt, max_output_tokens=max_out,
                                     json_schema=schema, timeout_seconds=timeout)
            ok = True
        except llm.LLMUnavailable as exc:
            text, ok = None, False
            err = str(exc)
        rec = {"step": step, "id": sid, "attempt": attempt, "ok": ok, "seconds": round(time.time() - t0, 1),
               **_last_usage}
        _last_usage.clear()
        with open(_usage(sid), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec) + "\n")
        if ok:
            try:
                return json.loads(text)
            except ValueError:
                err = "bad json"
        print(f"  retry {sid} {step}: {err[:80]}")
        time.sleep(5)
    return None


ANSWER_RULES = """answer_type is one of: number, name, list, yes_no, date.
   - number: a plain number with no commas, units or % sign (a percentage is written as shown, e.g. 12.5 for 12.5%). Give the full value unless the question asks for rounding.
   - name: the exact text of the cell that answers (a state, a cause, a hospital, a category...).
   - list: a JSON array of exact cell texts (or numbers), 2 to 5 items; order does not matter.
   - yes_no: "yes" or "no".
   - date: ISO format: "YYYY-MM-DD" for a day, "YYYY-MM" for a month, "YYYY" for a year."""

PROGRAM_RULES = """program: Python 3 using pandas (you may also import numpy, openpyxl, re, math, datetime). It must read the file by its bare name '{file}' in the current directory with pd.read_excel(...) (always pass sheet_name explicitly) or pd.read_csv(...), compute the answer from the data (never hard-code the answer), and assign it to a variable named result: an int or float for number, a str for name or date (ISO as above), a list for list, and the string "yes" or "no" for yes_no. No printing, no file writing, no network, no other imports. For Excel sheets with title rows and multi-row headers, read with header=None and locate rows and columns by matching their label text (strip spaces, dots and footnote markers) rather than trusting fixed positions; with header=None the pandas row index is the Excel row number minus 1 and the column index is the Excel column position minus 1. Convert numbers stored as text (commas, '*', footnote markers) before arithmetic. Beware: with header=None a year or code in a column that also holds decimals is read as a float (2024 becomes 2024.0, so str() gives '2024.0'); compare such labels numerically or normalise them first. CSV dates are read as text unless you parse them."""

RENDER_NOTE = """How to read the rendering:
- Excel sheets are shown as rows "rN: A=value | B=value ..." with Excel row numbers and column letters; empty cells are omitted. A line break inside a cell is shown as \\n (normalise whitespace when you match labels).
- CSV files are shown the same way; r1 is the header line and r2 is the first data row (pandas index 0).
- Large sheets show the first rows, a sample of rows, the last rows and a profile of every column (counts, min, max, sum, value counts)."""

GEN_SYSTEM = ("You write a held-out test set for a system that answers plain-language questions about spreadsheets. "
              "You are given a text rendering of one real public government spreadsheet. You write questions that a real "
              "analyst, clinician or program manager would type, each with exactly one correct answer computed from the file, "
              "and a short pandas program that computes it. Reply with JSON only.")

GEN_PROMPT = """Workbook file name: {file}
Publisher: {publisher}

{render_note}

<<<RENDERING
{rendering}
RENDERING>>>

Write {n} questions about this workbook.

Rules for each question:
1. Wording: plain language, the way a busy analyst or clinician would ask a colleague. Do NOT copy column headers, row labels or cell text verbatim; paraphrase them the way people do (for example "folks 65 and older" rather than "65 years and over", "kids with no coverage" rather than "Uninsured, under 19 years"). Proper names (states, hospitals, drugs, causes, places) stay recognisable. One sentence. Never mention row numbers, column letters, sheet names or file names.
2. Exactly one correct answer, with no judgement calls. Name the year or period, the group, and the measure whenever the sheet has several (number vs percent, age-adjusted vs crude, estimate vs standard error, current vs constant dollars). If the same figure appears on several sheets, make the question specific enough that every sheet gives the same answer. Never ask about footnotes, notes, flags, standard errors, table titles, or cells marked unreliable, suppressed or not available.
3. You must be able to work out the answer exactly from the rendering above (shown rows, or the column profiles for large sheets). Only ask about sheets shown in detail. Your stated answer must be exactly right.
4. {kinds_rule}
5. {answer_rules}
6. {program_rules}

Return JSON: {{"questions": [{{"question": "...", "sheet": "sheet name, or empty for a CSV", "kind": "...", "answer_type": "...", "answer": "the answer as a string (a JSON array string for list)", "program": "..."}}]}}"""

GEN_SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "string"}, "sheet": {"type": "string"}, "kind": {"type": "string"},
                       "answer_type": {"type": "string", "enum": ["number", "name", "list", "yes_no", "date"]},
                       "answer": {"type": "string"}, "program": {"type": "string"}},
        "required": ["question", "sheet", "kind", "answer_type", "answer", "program"]}}},
    "required": ["questions"]}

VER_SYSTEM = ("You check questions about a spreadsheet. You are given a text rendering of one real public government "
              "workbook and some questions. For each question, work out the answer yourself from the rendering and write a "
              "short pandas program that computes it from the file. Reply with JSON only.")

VER_PROMPT = """Workbook file name: {file}
Publisher: {publisher}

{render_note}

<<<RENDERING
{rendering}
RENDERING>>>

Questions:
{questions}

For each question give its answer and a program.
- {answer_rules}
- {program_rules}
- If a question is ambiguous (it has two or more reasonable answers in this workbook) or cannot be answered from it, set "answer" to "AMBIGUOUS" and still write your best program.

Return JSON: {{"answers": [{{"id": "question id", "answer": "the answer as a string (a JSON array string for list)", "program": "..."}}]}}"""

VER_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "answer": {"type": "string"}, "program": {"type": "string"}},
        "required": ["id", "answer", "program"]}}},
    "required": ["answers"]}


KINDS = ("lookup (one value), filtered_count, filtered_sum, average, top_n (a list of 2 to 5 names), comparison (which "
         "of two is larger, or the difference between two), yes_no (a true/false check), date_period (which year, month "
         "or date had the most or least, or a total over a period), group_by (which group has the largest total or "
         "average)")
KINDS_RULE = ("Mix the kinds across the {n} questions, using at least four different kinds from: " + KINDS
              + ". Use at least two answer types other than number when the data allows.")
SECOND_ROUND_KINDS_RULE = ("Give each of the {n} questions a different kind from: " + KINDS + ". Three of them must be "
                           "a filtered_sum (a total over the rows that meet a condition), an average (a mean over rows "
                           "or over a period) and a filtered_count (how many rows meet a condition), each over data "
                           "the sheet holds as separate rows or columns, never one printed figure looked up. Use at "
                           "least two answer types other than number when the data allows.")


THIRD_ROUND_KINDS_RULE = (
    "Kinds, from: " + KINDS + ". At least four of the {n} questions must be an aggregate over a SET of lines that the "
    "question describes: one filtered_sum (a total over the lines that meet a condition), one average (a mean over the "
    "lines of a group, a category or a period), one filtered_count (how many lines meet a condition), and one more "
    "filtered_sum or average. The set is described by a condition, a group, a period or a category (every line above a "
    "threshold, every member of a group, every period of a span, every line of a category), never one named line; and "
    "each is computed over data the sheet holds as separate rows or columns, never one printed figure looked up, so the "
    "program adds up, averages or counts the separate lines itself and leaves out the sheet's own total and subtotal "
    "lines. The other two questions each take a different kind from the rest of the list. Use at least two answer "
    "types other than number when the data allows.\n"
    "   Style: give each question a \"style\", \"terse\" or \"full\". Exactly three of the {n} are terse and the "
    "other three full; you choose which, and at least two of the terse ones are among the aggregates. A full question "
    "follows rule 1. A terse question is worded instead the way a person types into a chat box: one short line, not a "
    "complete sentence when a person would not write one; lower case allowed; no column header or row label copied "
    "word for word; values named the way people say them; units and rounding left unstated unless the answer needs "
    "them. A terse question must still have exactly one right answer on the sheet (rule 2 holds): keep whatever pins "
    "the period, the group and the measure when the sheet has several, and drop only what a person would drop.")
THIRD_ROUND_GEN_SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "string"}, "sheet": {"type": "string"}, "kind": {"type": "string"},
                       "style": {"type": "string", "enum": ["terse", "full"]},
                       "answer_type": {"type": "string", "enum": ["number", "name", "list", "yes_no", "date"]},
                       "answer": {"type": "string"}, "program": {"type": "string"}},
        "required": ["question", "sheet", "kind", "style", "answer_type", "answer", "program"]}}},
    "required": ["questions"]}
_KIND_FIELD = '"kind": "...", '


def kinds_rule(sid, n):
    """The first round's rule 4 as it was written, or the second round's: six kinds, a sum, an average and a count
    among them (the forms the first round barely held); or the third round's: four aggregates over a set of lines the
    question describes, and three of the six worded tersely (the fourth round's too)."""
    if aggregate_round(sid):
        return THIRD_ROUND_KINDS_RULE.format(n=n)
    return (SECOND_ROUND_KINDS_RULE if second_round(sid) else KINDS_RULE).format(n=n)


def gen_prompt(sid):
    """The question writer's prompt: GEN_PROMPT as written, and in the third round with "style" among the fields each
    question returns (and in the fourth)."""
    if not aggregate_round(sid):
        return GEN_PROMPT
    assert GEN_PROMPT.count(_KIND_FIELD) == 1
    return GEN_PROMPT.replace(_KIND_FIELD, _KIND_FIELD + '"style": "terse or full", ')


def gen_schema(sid):
    return THIRD_ROUND_GEN_SCHEMA if aggregate_round(sid) else GEN_SCHEMA


def load(sid):
    meta = json.load(open(os.path.join(ROOT, "work", "render", sid + ".json"), encoding="utf-8"))
    text = open(os.path.join(ROOT, "work", "render", sid + ".txt"), encoding="utf-8").read()
    return meta, text


def generate(ids):
    os.makedirs(os.path.join(ROOT, "work", "gen"), exist_ok=True)
    for rec in records():
        sid = rec["id"]
        out = os.path.join(ROOT, "work", "gen", sid + ".json")
        if (ids and sid not in ids) or os.path.exists(out):
            continue
        meta, text = load(sid)
        prompt = gen_prompt(sid).format(file=meta["file"], publisher=rec["publisher"], render_note=RENDER_NOTE,
                                        rendering=text, n=N_QUESTIONS, kinds_rule=kinds_rule(sid, N_QUESTIONS), answer_rules=ANSWER_RULES,
                                        program_rules=PROGRAM_RULES.format(file=meta["file"]))
        res = call("generate", sid, GEN_SYSTEM, prompt, gen_schema(sid))
        if res is None:
            print(f"gen FAIL {sid}")
            continue
        qs = res.get("questions", [])
        for i, q in enumerate(qs):
            q["qid"] = f"{sid}#{i + 1}"
        json.dump({"id": sid, "file": meta["file"], "questions": qs}, open(out, "w", encoding="utf-8", newline="\n"), indent=1)
        cost, pin, pout = spent(_usage(sid))
        print(f"gen {sid}: {len(qs)} questions; est ${cost:.2f} ({pin} in / {pout} out)")


MORE_SUFFIX = """

These questions were already written for this workbook. Write {n} NEW questions that differ from them in substance (other rows, measures, groups or kinds), following every rule above:
{previous}"""


def more(ids):
    """Top-up round: more candidates for the named workbooks, appended to gen/<id>.json."""
    for rec in records():
        sid = rec["id"]
        path = os.path.join(ROOT, "work", "gen", sid + ".json")
        if not ids or sid not in ids or not os.path.exists(path):
            continue
        g = json.load(open(path, encoding="utf-8"))
        meta, text = load(sid)
        prev = "\n".join("- " + q["question"] for q in g["questions"])
        prompt = gen_prompt(sid).format(file=meta["file"], publisher=rec["publisher"], render_note=RENDER_NOTE,
                                        rendering=text, n=N_QUESTIONS, kinds_rule=kinds_rule(sid, N_QUESTIONS), answer_rules=ANSWER_RULES,
                                        program_rules=PROGRAM_RULES.format(file=meta["file"])) + \
            MORE_SUFFIX.format(n=N_QUESTIONS, previous=prev)
        res = call("generate_more", sid, GEN_SYSTEM, prompt, gen_schema(sid))
        if res is None:
            print(f"more FAIL {sid}")
            continue
        start = len(g["questions"])
        new = res.get("questions", [])
        for i, q in enumerate(new):
            q["qid"] = f"{sid}#{start + i + 1}"
        g["questions"].extend(new)
        g["rounds"] = g.get("rounds", 1) + 1
        json.dump(g, open(path, "w", encoding="utf-8", newline="\n"), indent=1)
        cost, pin, pout = spent(_usage(sid))
        print(f"more {sid}: +{len(new)} questions; est ${cost:.2f}")


def verify(ids):
    os.makedirs(os.path.join(ROOT, "work", "ver"), exist_ok=True)
    for rec in records():
        sid = rec["id"]
        src = os.path.join(ROOT, "work", "exec1", sid + ".json")
        out = os.path.join(ROOT, "work", "ver", sid + ".json")
        if (ids and sid not in ids) or not os.path.exists(src):
            continue
        previous = json.load(open(out, encoding="utf-8"))["answers"] if os.path.exists(out) else []
        answered = {a.get("id") for a in previous}
        kept = [q for q in json.load(open(src, encoding="utf-8"))["questions"]
                if q["pass1"] and q["qid"] not in answered]
        if not kept:
            continue
        meta, text = load(sid)
        epath = os.path.join(ROOT, "work", "retry_errors.json")
        errors = json.load(open(epath, encoding="utf-8")) if os.path.exists(epath) else {}

        def line(q):
            d = {"id": q["qid"], "question": q["question"], "answer_type": q["answer_type"]}
            if q["qid"] in errors:
                d["previous_attempt_error"] = errors[q["qid"]]
            return json.dumps(d, ensure_ascii=False)

        qtext = "\n".join(line(q) for q in kept)
        if any(q["qid"] in errors for q in kept):
            qtext += ("\n\nA question with previous_attempt_error: an earlier program of yours for it crashed with that "
                      "error. Title rows often repeat words from the header row, so match header rows and labels "
                      "exactly (after normalising whitespace) or by their position, and write a corrected program.")
        prompt = VER_PROMPT.format(file=meta["file"], publisher=rec["publisher"], render_note=RENDER_NOTE,
                                   rendering=text, questions=qtext, answer_rules=ANSWER_RULES,
                                   program_rules=PROGRAM_RULES.format(file=meta["file"]))
        res = call("verify", sid, VER_SYSTEM, prompt, VER_SCHEMA)
        if res is None:
            print(f"ver FAIL {sid}")
            continue
        asked = {q["qid"] for q in kept}
        new = [a for a in res.get("answers", []) if a.get("id") in asked]
        json.dump({"id": sid, "answers": previous + new}, open(out, "w", encoding="utf-8", newline="\n"), indent=1)
        cost, pin, pout = spent(_usage(sid))
        print(f"ver {sid}: {len(res.get('answers', []))} answers for {len(kept)}; est ${cost:.2f}")


if __name__ == "__main__":
    _install_usage_hook()
    step, ids = sys.argv[1], set(sys.argv[2:])
    {"generate": generate, "more": more, "verify": verify}[step](ids)
    cost, pin, pout = spent(USAGE)
    cost2, pin2, pout2 = spent(SECOND_ROUND_USAGE)
    cost3, pin3, pout3 = spent(THIRD_ROUND_USAGE)
    cost4, pin4, pout4 = spent(FOURTH_ROUND_USAGE)
    cost5, pin5, pout5 = spent(FIFTH_ROUND_USAGE)
    print(f"fifth round est ${cost5:.2f}: {pin5} prompt tokens, {pout5} output+thinking tokens")
    print(f"fourth round est ${cost4:.2f}: {pin4} prompt tokens, {pout4} output+thinking tokens")
    print(f"third round est ${cost3:.2f}: {pin3} prompt tokens, {pout3} output+thinking tokens")
    print(f"second round est ${cost2:.2f}: {pin2} prompt tokens, {pout2} output+thinking tokens")
    print(f"first round total est ${cost:.2f}: {pin} prompt tokens, {pout} output+thinking tokens")
