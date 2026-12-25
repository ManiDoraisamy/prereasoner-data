"""The questions each API key was answered: the count the Prereasoner API is billed by (owner, 2026-12-08: $0.018 a
question, the first 100 of each key free).

One row per key and month in ``chat.api_usage`` (chat migration 13), kept when the key's conversations lapse thirty days
after their last turn (engine/conversations.py): the count is the billing record, and it holds the key's name, the
month and the number only, never a question, a table or an answer. A question counts once, when the reply that stands
at its turn's end is an answer (orchestrator/server.py ``_api_turn``: the retry's reply where a retry took the first
answer's place, else the first); a refused request, a failed turn, a reply that the sheet cannot answer the question
and a turn that asked the engine nothing count none. The chat service has no database, so it counts through the engine (``POST /api/usage/question``).

  python -m engine.api_usage      each key's questions by month, its first FREE_QUESTIONS free and the rest billable,
                                  priced at OPENAI_PRICE_REQUEST when that is set
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from engine.auth import is_api_principal
from engine.pg import _pg

FREE_QUESTIONS = 100


@dataclass(frozen=True)
class Month:
    """One key's questions in one month: how many of them its free questions covered, and how many are billable."""
    principal: str
    month: date
    questions: int
    free: int
    billable: int


def count_question(principal: str, connect=_pg) -> int:
    """Count one answered question for the API key ``principal``; returns the key's questions in every month."""
    if not is_api_principal(principal):
        raise ValueError("only an API key's questions are counted")
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute('INSERT INTO "chat"."api_usage" (principal, month, questions) '
                    "VALUES (%s, date_trunc('month', now() AT TIME ZONE 'UTC')::date, 1) "
                    'ON CONFLICT (principal, month) DO UPDATE SET questions = "chat"."api_usage".questions + 1',
                    (principal,))
        cur.execute('SELECT SUM(questions) FROM "chat"."api_usage" WHERE principal = %s', (principal,))
        total = int(cur.fetchone()[0])
        conn.commit()
        return total
    finally:
        conn.close()


def months(rows) -> list[Month]:
    """``(principal, month, questions)`` rows as each key's months in order, the key's first FREE_QUESTIONS questions
    free, earliest month first."""
    out, used = [], {}
    for principal, month, questions in sorted(rows):
        before = used.get(principal, 0)
        free = min(questions, max(0, FREE_QUESTIONS - before))
        used[principal] = before + questions
        out.append(Month(principal, month, questions, free, questions - free))
    return out


def _price() -> Decimal | None:
    try:
        price = Decimal(os.environ.get("OPENAI_PRICE_REQUEST", "").strip())
    except InvalidOperation:
        return None
    return price if price > 0 else None


def main() -> None:
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute('SELECT principal, month, questions FROM "chat"."api_usage"')
        read = months(cur.fetchall())
        conn.commit()
    finally:
        conn.close()
    price = _price()
    print(f"{'key':<24} {'month':<8} {'questions':>9} {'free':>5} {'billable':>8}" + (f" {'amount':>9}" if price else ""))
    for row in read:
        amount = f" {price * row.billable:>9.2f}" if price else ""
        print(f"{row.principal:<24} {row.month:%Y-%m}  {row.questions:>9} {row.free:>5} {row.billable:>8}{amount}")
    if not read:
        print("no API key has been answered a question")


if __name__ == "__main__":
    main()
