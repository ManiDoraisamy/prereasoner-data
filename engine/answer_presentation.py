"""One deterministic renderer for engine-owned results on every product surface."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from typing import Any

from engine.calculation_status import SERVED
from engine.numeric import has_integer_padding


UNAVAILABLE_REPLY = "Prereasoner couldn't answer that right now. Please ask again in a moment."
BUSY_REPLY = "Prereasoner is busy right now. Please send your question again shortly."
SIGN_IN_REPLY = "Your sign-in has expired. Reload Prereasoner, then ask again."
CONVERSATION_LIMIT_REPLY = "Your account has reached its limit of saved conversations. Delete an old one, then ask again."
FULL_CONVERSATION_REPLY = "This conversation is full. Start a new chat to keep asking."
UNREAD_REPLY = ("I couldn't find a way to answer that from your sheets. Try asking again with the column "
                "names as they appear in the sheet.")
# Engine text that describes code rather than the request: an exception name, a query, a payload,
# a status line or an address. Users see a sentence; the raw text stays in the trace.
_TECHNICAL = re.compile(r"^[A-Za-z_.]*(?:Error|Exception)\b|Traceback|\bSQL\b|psycopg|[{}]|\bHTTP \d{3}\b|https?://",
                        re.I)


def error_reply(shaped: dict[str, Any]) -> str:
    """A failed engine call as one sentence the user can act on. The engine's own text reaches the
    user only when it was written for them; a 500, a lost connection or an exception message showed
    as "internal server error" or the engine's internal address (2026-10-04)."""
    error = str(shaped.get("error") or "")
    status = shaped.get("http_status")
    if re.search(r"\bconversation (?:storage )?limit reached\b", error, re.I):
        return CONVERSATION_LIMIT_REPLY
    if re.search(r"\btoo many (?:analyses|revisions)\b|\b(?:workbook|state) is too large\b", error, re.I):
        return FULL_CONVERSATION_REPLY
    if re.match(r"planner:", error):
        # The search read no query from the question ("planner: no valid AST candidate"): the words reached a
        # Sheets user as the whole reply (2026-10-05). Asking again unchanged would not help.
        return UNREAD_REPLY
    if status in (429, 503) or re.search(r"\bbusy\b", error, re.I):
        return BUSY_REPLY
    if status == 401 or re.search(r"\bsign in required\b", error, re.I):
        return SIGN_IN_REPLY
    if shaped.get("unreachable") or (status or 0) >= 500 or not error or _TECHNICAL.search(error):
        return UNAVAILABLE_REPLY
    return error


def unreadable_measure_reason(column, cells, function="SUM"):
    """The reply when the measure a question names has cells that are not numbers (one entry per cell, as
    engine/query_contract.unreadable_cells lists them). The request's answer and the currency check say it in these
    words: how many cells, and the first distinct ones."""
    distinct = list(dict.fromkeys(cells))
    shown = ", ".join(repr(cell) for cell in distinct[:3]) + (f" and {len(distinct) - 3} more"
                                                              if len(distinct) > 3 else "")
    held = "a value that isn't a number" if len(cells) == 1 else f"{len(cells)} values that aren't numbers"
    done = "averaged" if function == "AVG" else "totaled"
    return f"The {column} column has {held} ({shown}), so it can't be {done}."


def unread_words_reply(words, options=()) -> str:
    """A reply naming question words no reading of the sheets reads, and the columns they could mean."""
    quoted = " and ".join(f"“{word}”" for word in words)
    verb = "means" if len(words) == 1 else "mean"
    if options:
        listed = options[0] if len(options) == 1 else ", ".join(options[:-1]) + " or " + options[-1]
        return f"I couldn't tell which column {quoted} {verb}. Did you mean {listed}?"
    return f"I couldn't tell what {quoted} {verb} in your sheets. Ask again with the column's name as the sheet spells it."


def clarify_reply(clarify: dict[str, Any]) -> str:
    """The engine's clarification: its reason as one sentence, with the question it proposes quoted as one the user
    can send. One without a reason or a proposal names the words it could not read. Only the reason asks: whoever
    writes one with something to choose ends it with the question (engine/calculations/registry.py). Until 2026-12-25
    a reason that asked nothing got "Which interpretation should I use?" after it, with nothing to choose: "I couldn't
    confirm this amount in USD. Which interpretation should I use?"."""
    proposed = str(clarify.get("proposed") or "").strip()
    dropped = [str(word).strip() for word in clarify.get("dropped") or () if str(word).strip()]
    if not clarify.get("reason") and not proposed and dropped:
        return unread_words_reply(dropped)
    reason = str(clarify.get("reason") or "I need one more detail before I can answer that.").strip()
    sentence = reason if reason[-1:] in ".?!" else reason + "."
    return f"{sentence} Try asking: “{proposed}”" if proposed else sentence


_OFFERED = re.compile(r"Try asking: “([^”]+)”\s*$")


def offered_question(reply: Any) -> str:
    """The question a clarification offered (`clarify_reply`), read back from its reply so a "yes" can
    accept it: the chat model sees no earlier replies, and "yes" had nothing to accept (2026-10-04)."""
    match = _OFFERED.search(str(reply or ""))
    return match[1].strip() if match else ""


def unmatched_names(unmatched):
    """The names an unmatched-rows disclosure lists, as a sentence writes them."""
    shown = ", ".join(unmatched["names"])
    return f"{shown} and {unmatched['more']} more" if unmatched["more"] else shown


def unsure_reason(read_as: Any) -> str:
    """The question back when a reading cannot be stood behind: how it read the question, when that is known, so the
    person can see what was understood and ask again in the sheet's own terms."""
    if read_as:
        return (f"I read this as “{read_as}”, but I'm not confident that is what you asked. "
                "Ask again with the column names as your sheet spells them.")
    return ("I'm not confident I read this question right. "
            "Ask again with the column names as your sheet spells them.")


def _sure(confidence: Any) -> str:
    try:
        return f", {round(float(confidence) * 100)}% sure" if confidence is not None else ""
    except (TypeError, ValueError):
        return ""


def answered_reason(read_as: Any, confidence: Any) -> str:
    """What the mark of an answer the choice stands behind opens on (engine/tables.py answer_check): how the question
    was read and how sure the choice was."""
    if read_as:
        return f"I read this as “{_data_text(read_as)}”{_sure(confidence)}."
    return f"I am{_sure(confidence).replace(',', '', 1)} of this answer." if confidence is not None else "This is the answer I read from the sheet."


_UNHELD = {"thing": "the sheet may not say what you asked for", "whose": "the sheet may not hold who or what you asked about",
           "when": "the sheet's figures may be of another time than you asked about"}


def warned_reason(read_as: Any, also_read_as: Any, confidence: Any, alike: bool, unheld: str = "") -> str:
    """Why a likely-wrong answer carries its mark (engine/tables.py answer_check): how it was read and how sure the
    choice was, and what else the question may mean. A reading another column reads word for word like says the
    question does not tell the two apart; the read-as names each column by the sheet's letter. ``unheld``: what the
    sheet seems not to hold (engine/program/answer.py _as_held)."""
    read = f"I read this as “{_data_text(read_as)}”{_sure(confidence)}" if read_as else f"I'm not sure of this answer{_sure(confidence)}"
    also = _data_text(also_read_as or "")
    if unheld in _UNHELD:
        return f"{read}, but {_UNHELD[unheld]}."
    if alike and also:
        return f"{read}, but “{also}” reads the same way and gives another answer; the question does not say which."
    return f"{read}; it may also mean “{also}”." if also else f"{read}."


def erred_reason(read_as: Any, confidence: Any, unheld: str = "") -> str:
    """Why an answer is marked very likely wrong: how it was read and how sure the choice was, or what the sheet seems
    not to hold (_UNHELD)."""
    read = f"I read this as “{_data_text(read_as)}”{_sure(confidence)}" if read_as else "I could not read this question from the sheet"
    return f"This answer is very likely wrong. {read}{f', but {_UNHELD[unheld]}' if unheld in _UNHELD else ''}."


def retried_reason(reason: Any) -> str:
    """Why an answer came from the retry (engine/retry.py), and how the retry's query reads the question."""
    return f"Retried: Gemini 4 Neon wrote this query. {_data_text(reason or '')}".strip()


COLUMNS_LISTED = 40      # the columns of one table a reply names; the rest are counted
CELL_SHOWN = 80          # the characters of one of them it shows


def sheets_reply(sheets: list[dict[str, Any]]) -> str:
    """What the person's sheets hold (engine/tables.py sheets_held), as the reply to a message that asks about the
    sheets themselves: every table with its rows, the total rows it prints and its columns' names, one line a table; one
    without a header by the text of its first lines, which may name its columns or be records."""
    def named(sheet, table=None):
        name = _data_text(sheet["sheet"])
        # a name holding the mark would show it: "**Q3 *draft***"
        name = name if "*" in name else f"**{name}**"
        return name + (f" “{_data_text(table['title'])}”" if table and table["title"] else "")

    def size(table):
        totals = table.get("totals", 0)
        return f"{table['rows']:,} row" + ("" if table["rows"] == 1 else "s") + (f" and {totals:,} total rows" if totals > 1 else " and a total row" if totals else "")

    def listed(texts):
        shown = [_data_text(text) for text in texts[:COLUMNS_LISTED]]
        more = len(texts) - len(shown)
        return ", ".join(text if len(text) <= CELL_SHOWN else text[:CELL_SHOWN].rstrip() + "…" for text in shown) + (
            f" and {more} more" if more else "")

    def held_in(table):
        if table["columns"] is not None:
            return f"{size(table)}. Columns: {listed(table['columns'])}"
        lines = [f"“{listed(line)}”" for line in table["lines"]]
        if table["rows"] > len(lines):
            return f"{table['rows']:,} lines, the first {lines[0]}"
        return f"one line, {lines[0]}" if len(lines) == 1 else f"two lines, {lines[0]} and {lines[1]}"

    if len(sheets) == 1 and len(sheets[0]["tables"]) < 2:
        if not sheets[0]["tables"]:
            return f"Your sheet {named(sheets[0])} has no table."
        table = sheets[0]["tables"][0]
        return f"Your sheet {named(sheets[0], table)} has {held_in(table)}."
    lines = [f"- {named(sheet, table)}: {held_in(table)}" if table else f"- {named(sheet)}: no table"
             for sheet in sheets for table in sheet["tables"] or [None]]
    held = "Your sheet has these tables" if len(sheets) == 1 else f"I can see {len(sheets)} sheets"
    return f"{held}:\n\n" + "\n".join(lines)


def terminal_reply(shaped: dict[str, Any]) -> str:
    """Render the engine's terminal facts, without an external presentation model."""
    if shaped.get("status") == "described":
        return sheets_reply(shaped.get("sheets") or [])
    if shaped.get("status") == "clarify":
        return clarify_reply(shaped.get("clarify") or {})
    if shaped.get("status") == "error":
        return error_reply(shaped)
    answer = shaped.get("answer") or {}
    rows = answer.get("rows") or []
    notes = []
    unmatched = shaped.get("unmatched") or {}
    if unmatched.get("rows"):
        # The names say which rows: "1 of 23 source rows could not be matched (Brussels (a city in Germany)) and
        # was excluded" (planted-text test, 2026-10-08; one row "were excluded" until 2026-10-09).
        named = f" ({unmatched_names(unmatched)})" if unmatched.get("names") else ""
        notes.append(f"{unmatched['rows']} of {unmatched.get('of', '?')} source rows could not be matched{named} "
                     f"and {'was' if unmatched['rows'] == 1 else 'were'} excluded.")
    # A warned, erred or retried answer says so by its mark (the response's ``check``, engine/tables.py answer_check),
    # whose reason opens on a click beside a Retry: the reply is the answer alone (owner, 2026-11-21).
    # How the question was read is the turn's "read as" line (the engine's ``read_as``), never a paragraph here:
    # appended to the answer, it was a second answer to read (2026-10-04).
    suffix = ("\n\n" + " ".join(notes)) if notes else ""
    # A result that holds nothing is a reading to question, never a statement that the data is absent: on real sheets
    # 34 of 186 replies said so while the rows existed (2026-11-01). The own-data path's is an answer the choice made
    # among its readings, each beside what it returns, and carries its mark (engine/program/answer.py _listing): "who
    # earns more than 200k" is nobody, and the total of cells left blank is not recorded (2026-12-26).
    if all(blank_cell(value) for row in rows for value in row):
        if (shaped.get("check") or {}).get("level"):
            return ("Not recorded" if rows else "None: no row matches.") + suffix
        return clarify_reply({"reason": unsure_reason(shaped.get("read_as"))}) + suffix
    if len(rows) == 1 and len(rows[0]) == 1:
        currency = figure_currency(shaped)
        value = _data_text(readable_value(shaped, rows[0][0]))
        return (f"{value} {currency}" if currency else value) + suffix
    columns = answer.get('columns') or []
    if columns and all(len(row) == len(columns) for row in rows):
        # A long answer lists its first rows and says how many there are. "The result and its reasoning are
        # shown in the workbook" pointed at nothing in the Sheets sidebar, which has no workbook: a total by
        # Plan and Currency over 160 rows showed no number at all (2026-10-05).
        shown = rows[:10]
        preview = _listed(columns, shown, answer.get('column_provenance'), output_currency(shaped), shaped.get('unit'))
        while len(preview) > 2000 and len(shown) > 1:
            shown = shown[:-1]
            preview = _listed(columns, shown, answer.get('column_provenance'), output_currency(shaped), shaped.get('unit'))
        if len(preview) <= 2000:
            if len(shown) < len(rows):
                preview += f"\n\nThe first {len(shown)} of {len(rows):,} rows."
            return preview + suffix
    return f"The answer has {len(rows):,} rows, each too long to show here." + suffix


def _listed(columns: list, rows: list, provenance: Any, currency: str, unit: str | list | None = None) -> str:
    """Rows as reply lines: one row is one line, several are a list, and a one-column answer lists
    its values without repeating the column's name. A quantity the engine computed (provenance
    `measure`) is written as a one-number answer writes it, and an amount in a column named for the
    verified currency to the cent, one line's own among them ("Total \u2192 USD: 608.415294186114182622" of the largest
    order in dollars, 2026-12-28); a value taken from the data (a year, an ID) is written as it is. "which
    country has the most deposits?" was answered "- country: Switzerland; sum: 1550" one line under
    Switzerland's total as "1,550", and "total_usd: 3495" named neither a reader's words nor cents
    (Chrome gate, 2026-10-04). ``unit``: how each column's figures are written (engine/program/output.py reply_unit), one for
    them all of an answer of one column: "percent", a share read in percent (the average growth of each region was 0.0825
    and 0.21, and 0.0825 stood beside its total sales, 2026-12-26); "as written", a year or a code; "figure", one the
    retry's query worked out (engine/tables.py retried_unit), whose averages were told "33.3333333333"."""
    measures = _measures(columns, provenance)
    units = unit if isinstance(unit, list) and len(unit) == len(columns) else [unit if isinstance(unit, str) else None] * len(columns)
    labels = [_label(name, currency) for name in columns]
    money = [bool(currency) and currency in label.split() for label in labels]

    def cell(index, value):
        if blank_cell(value):
            return 'Not recorded'
        if units[index] or index in measures or money[index]:     # else a cell, which stands as it is
            value = _figure(value, units[index], money[index])
        return _data_text(value)

    if len(columns) == 1:
        lines = [cell(0, row[0]) for row in rows]
    else:
        lines = ['; '.join(f'{label}: {cell(index, value)}'
                           for index, (label, value) in enumerate(zip(labels, row))) for row in rows]
    return lines[0] if len(lines) == 1 else '\n'.join('- ' + line for line in lines)


def _measures(columns: list, provenance: Any) -> frozenset[int]:
    """The answer columns the engine computed, as its column provenance marks them. Without a record
    for every column nothing is formatted: a year is never written as "2,026"."""
    if not isinstance(provenance, list) or len(provenance) != len(columns):
        return frozenset()
    return frozenset(index for index, record in enumerate(provenance)
                     if isinstance(record, dict) and record.get('measure') is True)


def _label(name: Any, currency: str) -> str:
    """A column name as a reader writes it: "customer_name" is "customer name", and the verified
    output currency is its code ("total_usd" is "total USD")."""
    words = str(name).replace('_', ' ').split()
    if currency:
        words = [currency if word.casefold() == currency.casefold() else word for word in words]
    return _data_text(' '.join(words)) or 'value'


def blank_cell(value: Any) -> bool:
    """An empty cell: serving writes a missing value as "", which answered a blank cell with an
    empty reply (2026-10-04)."""
    return value is None or not str(value).strip()


def _data_text(value: Any) -> str:
    """A cell as reply text, on one line. Replies render Markdown links, so a link written in a cell
    ("[x](https://…)") is broken apart and shown as the text it is: a shared sheet cannot put a live
    link in an answer."""
    return re.sub(r"\]\s*\(", "] (", re.sub(r"\s+", " ", str(value)).strip())


def readable_value(shaped: dict[str, Any], value: Any) -> str:
    """The engine's one-number answer as a reply writes it: a share of a whole as a percentage (the engine's `unit`), a
    number that only names something (a year, a code) as it is ("When was Acme founded?" was answered "1,987" and a zip
    "2,139", 2026-12-25), one rounded as the question asks with its own decimals, which were "2.68" of three places, and its
    thousands parted ("102000" to the nearest thousand, 2026-12-26), any other by `readable_scalar`, to the cent in a
    verified currency."""
    unit = shaped.get("unit")
    return _figure(value, unit if isinstance(unit, str) else None, bool(figure_currency(shaped)))


def _figure(value: Any, unit: str | None, money: bool) -> str:
    """One figure of a reply, alone (`readable_value`) or in a list (`_listed`): each had its own writer until 2026-12-29."""
    if unit == "percent":     # a cell that writes its own sign stands as it is
        return readable_percent(value)
    text = str(value).strip()
    plain = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text) is not None
    if unit == "in percent":
        return f"{text}%" if plain else text
    if unit in ("as written", "rounded") and not money:
        return f"{Decimal(text):,}" if unit == "rounded" and plain else text
    return readable_scalar(value, money)


def readable_percent(value: Any) -> str:
    """A verified fraction as a percentage: 0.3 is "30%", 0.62318... is "62.32%"."""
    text = str(value).strip()
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text):
        return text
    with localcontext() as context:
        context.prec = max(28, len(text) + 10)
        percent = (Decimal(text) * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
    return f"{percent:,f}%"


def readable_scalar(value: Any, money: bool) -> str:
    """The engine's scalar as a reply writes it: thousands grouped, an amount of money to the cent,
    and any other fraction above one to two decimals (the workbook keeps the exact value). The
    fallback for a Belgium total in US dollars was "365.631 USD", which reads as 365,631 dollars
    wherever a dot groups thousands; the presentation model had read it that way itself, and wrote
    a whole-dollar total as "$70,401.50" after an earlier "$37,471.50" (2026-10-01)."""
    text = str(value).strip()
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text) or has_integer_padding(text):     # a code ("02139") is no number
        return text
    number = Decimal(text)
    if money or ("." in text and abs(number) >= 1):
        with localcontext() as context:
            context.prec = max(28, len(text) + 10)
            return f"{number.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"
    if "." not in text:
        return f"{number:,}"
    digits = 3
    while digits < 28 and number != 1 and abs(Decimal(f"{number:.{digits}g}")) == 1:     # 0.9996 is not one
        digits += 1
    return f"{number:.{digits}g}"


def output_currency(shaped: dict[str, Any]) -> str:
    """The ISO code the engine verified the answer is in: a satisfied currency calculation that
    converted the rows into it or found them already in it, or a partial one that converted those a
    rate reached. A bare "70401" for a converted total named no currency at all (Chrome pass,
    2026-09-30)."""
    return _verified_currency(shaped)[0]


def figure_currency(shaped: dict[str, Any]) -> str:
    """The same of an answer of one number, where that number is an amount of money in full, as the engine reads its
    program (the record's ``figure``): "how many orders are above 100 USD" is 3 and not "3.00 USD", and 245.75 of a
    column in millions names no currency beside it."""
    code, figure = _verified_currency(shaped)
    return code if figure else ""


def _verified_currency(shaped: dict[str, Any]) -> tuple[str, bool]:
    for calculation in shaped.get("calculations") or ():
        if (isinstance(calculation, dict) and calculation.get("specification") == "currency"
                and calculation.get("status") in SERVED
                and calculation.get("realization") in ("converted", "identity")):
            target = str(calculation.get("target") or "").strip().upper()
            if re.fullmatch(r"[A-Z]{3}", target):
                return target, calculation.get("figure") is not False
    return "", False


