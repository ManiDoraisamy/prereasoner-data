"""NON-GEO knowledgebase links over pre-synchronized facts, through the served entry (KnowledgeReasoner.serve). An
uploaded table of a non-geo type (hospital/...) reaches its knowledgebase table's attributes through the request's
links, filtered by country, aggregating the uploaded metric; entities not in the knowledgebase's words reach nothing
(serving never fetches or writes shared facts). Live world Postgres.

  Needs a synced world Postgres (docker-compose + db/sync) and KB_PG_* env vars set.
  python -m tests.test_nongeo
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

from engine.program.connected import ARROW

HOSP = {"name": "hospitals", "columns": ["hospital", "beds"], "rows": [
    ["Massachusetts General Hospital", 100], ["Cleveland Clinic", 80],
    ["Johns Hopkins Hospital", 60], ["Charite", 50]]}              # Charite = Berlin/Germany -> excluded from US
# The demo sheets (web/public/dataset/formfacade-bank-deposits, neartail-catering,
# formesign-hospital-transfers). Countries: UBS and Credit Suisse Switzerland, Deutsche Bank Germany, BNP
# Paribas France, JPMorgan Chase United States, Barclays United Kingdom; the French Laundry and Eleven Madison
# Park United States; Toronto Western Canada, Charite Germany, the other four hospitals United States. The demo sheet's
# Toronto General Hospital is not in the knowledgebase (its nearest, Toronto East General Hospital, is another
# hospital), so these cases name one it holds; TORONTO_GENERAL keeps the demo's row.
BANKS = {"name": "deposits", "columns": ["bank", "account manager", "deposits"], "rows": [
    ["UBS", "Martin Keller", 900], ["Credit Suisse", "Anna Roth", 650], ["Deutsche Bank", "Jonas Weber", 700],
    ["BNP Paribas", "Claire Dubois", 550], ["JPMorgan Chase", "Emily Park", 1200],
    ["Barclays", "Oliver Grant", 500]]}
CATERING = {"name": "catering", "columns": ["restaurant", "event", "amount"], "rows": [
    ["The French Laundry", "Wine Dinner", 5200], ["Noma", "Chef Residency", 4800],
    ["Osteria Francescana", "Truffle Gala", 3900], ["Eleven Madison Park", "Private Tasting", 4400],
    ["The Fat Duck", "Anniversary Menu", 3600], ["El Celler de Can Roca", "Harvest Feast", 4100]]}
TRANSFERS = {"name": "transfers", "columns": ["hospital", "signed", "transfers"], "rows": [
    ["Mayo Clinic", "2026-08-04", 14], ["Massachusetts General Hospital", "2026-08-06", 11],
    ["Johns Hopkins Hospital", "2026-08-08", 9], ["Cleveland Clinic", "2026-08-11", 12],
    ["Charite", "2026-08-13", 7], ["Toronto Western Hospital", "2026-08-15", 8]]}
TORONTO_GENERAL = {**TRANSFERS, "rows": [*TRANSFERS["rows"][:-1], ["Toronto General Hospital", "2026-08-15", 8]]}


def _scalar(res):
    rows = (res or {}).get("result", {}).get("rows") or []
    if rows and rows[0]:
        try:
            return int(float(str(rows[0][0]).replace(",", "")))
        except (ValueError, TypeError):
            return rows[0][0]
    return None


def main():
    if not os.environ.get("KB_PG_PASSWORD"):
        print("set KB_PG_PASSWORD"); return 1
    from engine.knowledge import KnowledgeReasoner
    R = KnowledgeReasoner()
    from regress.live_schema import live_schema, served
    schema = live_schema().name
    fails = []
    # -ies PLURALS must name the type (regression: the question gate matched only "<type>s?", so
    # "universities" never matched "university" and the whole family fell to the clarify path even
    # though the cells grounded). Positive UK + contrastive US on the same table.
    UNI = {"name": "applications", "columns": ["university", "applicants"], "rows": [
        ["Arts University Plymouth", 90], ["Bath Spa University", 60],          # Q145 (UK)
        ["Adelphi University", 120], ["Adams State University", 80]]}           # Q30 (US)
    for country, want in (("United Kingdom", 150), ("United States", 200)):
        ru = served(schema, R.serve, [UNI], f"total applicants for universities in {country}", schema)
        gu = _scalar(ru)
        print(f"applicants, {country} universities -> {gu} (exp {want})  model={(ru or {}).get('model','')[:46]}")
        if gu != want:
            fails.append(f"plural 'universities' {country} != {want} (got {gu})")

    # SUM the uploaded metric over US hospitals (every entity pre-synchronized in words)
    r1 = served(schema, R.serve, [HOSP], "total beds for hospitals in United States", schema)
    got1 = _scalar(r1)
    print(f"total beds, US hospitals -> {got1} (exp 240)  model={r1.get('model','')[:46]}")
    if got1 != 240:
        fails.append(f"SUM beds US != 240 (got {got1})")
    if "columns" not in (r1.get("result") or {}):                  # the client render reads result.columns (NOT .cols);
        fails.append("result missing 'columns' key — the UI table would render empty")  # the value alone isn't enough
    # A name no hospital matches reaches no country, so the total stays the matched hospitals'.
    unknown = {"name": "hospitals", "columns": ["hospital", "beds"], "rows": [*HOSP["rows"], ["Xqzv Kpltr", 40]]}
    r_unknown = served(schema, R.serve, [unknown], "total beds for hospitals in United States", schema)
    print(f"total beds, one unmatched -> {_scalar(r_unknown)}")
    if _scalar(r_unknown) != 240:
        fails.append(f"an unmatched hospital changed the US total: {_scalar(r_unknown)}")
    # COUNT US hospitals
    r2 = served(schema, R.serve, [HOSP], "how many hospitals in United States", schema)
    got2 = _scalar(r2)
    print(f"count US hospitals       -> {got2} (exp 3)")
    if got2 != 3:
        fails.append(f"COUNT US hospitals != 3 (got {got2})")
    exact_table = {"name": "hospital_fees", "columns": ["hospital", "commission"], "rows": [
        ["Massachusetts General Hospital", "9007199254740993.1"],
        ["Cleveland Clinic", "0.1"], ["Johns Hopkins Hospital", "0.1"],
        ["Charite", "9999999999999999.9"],
    ]}
    exact_result = served(schema, R.serve,
        [exact_table], "total commission for hospitals in United States", schema,
    )
    exact_rows = (exact_result or {}).get("result", {}).get("rows") or []
    exact_value = exact_rows[0][0] if exact_rows and exact_rows[0] else None
    # The request's tables hold a number as a spreadsheet holds it, a double (engine/program/store.py): the total is
    # the exact decimal sum of the US hospitals' cells as held, 9007199254740993.1 being held as 9007199254740994.0,
    # never a float sum of them, and it crosses the wire as text.
    held = sum((Decimal(repr(float(row[1]))) for row in exact_table["rows"] if row[0] != "Charite"), Decimal(0))
    print(f"exact commission, US     -> {exact_value} (exp {held})")
    try:
        exact_ok = Decimal(str(exact_value)) == held
    except Exception:  # noqa: BLE001
        exact_ok = False
    if not exact_ok or not isinstance(exact_value, str):
        fails.append(f"exact non-geo SUM rounded or used unsafe wire type (got {exact_value!r})")

    # Natural-language follow-up rewrites may add a predicate connective such as "named". The
    # typed planner already binds the exact uploaded value; coverage must not discard that valid
    # result merely because the connective is not represented in SQL.
    named_table = {"name": "transfers", "columns": ["hospital", "transfers"], "rows": [
        ["Mayo Clinic", 14], ["Massachusetts General Hospital", 11],
    ]}
    named_result = served(schema, R.serve,
        [named_table], "total transfers for hospitals named Mayo Clinic", schema,
    )
    named_rows = (named_result or {}).get("result", {}).get("rows") or []
    named_value = named_rows[0][-1] if named_rows and named_rows[0] else None
    try:
        named_ok = Decimal(str(named_value)) == Decimal("14")
    except Exception:  # noqa: BLE001
        named_ok = False
    if named_result.get("clarify") or not named_ok:
        fails.append(f"named entity predicate was incorrectly clarified (got {named_result!r})")

    # World dimensions of a non-geo entity (Chrome exploration, 2026-10-01/02): the entity's country as the
    # dimension of a grouped or ranked total, its country's continent as a filter, and the uploaded rows
    # ranked inside that filter. Each was declined; "how many transfers in Canada" read Canada as a
    # hospital name. Expected values are derived from the sheets above.
    def rows_of(response):
        return [[str(cell) for cell in row] for row in (response.get("result") or {}).get("rows") or []]

    for tables, question, expected in (
        ([BANKS], "which country has the most deposits?", [["Switzerland", "1550"]]),
        ([BANKS], "which country has the fewest deposits?", [["United Kingdom", "500"]]),
        ([BANKS], "which country has the most banks?", [["Switzerland", "2"]]),
        ([BANKS], "which bank has the most deposits in Europe?", [["UBS", "900"]]),
        ([BANKS], "total deposits for banks in Europe", [["3300"]]),
        ([CATERING], "which country spent the most on catering?", [["United States", "9600"]]),
        # "Mayo Clinic" is no hospital's name: its nearest, "Mayo Clinic Health System", is spelled
        # differently, so it reaches no country and is not counted (DECISIONS.md, 2026-10-09).
        ([TRANSFERS], "which country has the most transfers?", [["United States", "32"]]),
        ([TRANSFERS], "how many transfers in Canada?", [["8"]]),
        # Contrastive, same sheet: the hospitals are counted when the question counts hospitals.
        ([TRANSFERS], "how many hospitals are in Canada?", [["1"]]),
    ):
        response = served(schema, R.serve, tables, question, schema)
        got = rows_of(response)
        print(f"{question:48s} -> {got}")
        if got != expected or response.get("clarify") or response.get("error"):
            fails.append(f"{question!r}: expected {expected}, got {got} "
                         f"(clarify={response.get('clarify')}, error={response.get('error')})")
    # A hospital the knowledgebase lacks is never counted as the nearest other hospital of its city: the
    # spelling-agreement match counted Toronto General Hospital as Toronto East General Hospital (2026-10-09 to
    # 2026-11-30), which the meaning match and the Decisions API both decline (engine/kb_columns.py): the lookup gives it
    # no country. An answer that reads what the hospital link reaches leaves the line out and names it
    # (engine/program/connected.py unmatched), or keeps it as the line it is, whose hospital is found in no country; one
    # that reads only the sheet's own cells (the Toronto line itself, which is in Canada) counts no other hospital.
    lacked = served(schema, R.serve, [TORONTO_GENERAL], "how many transfers in Canada?", schema)
    looked_up = [view for view in lacked.get("views") or [] if ARROW in str(view.get("label") or "")]
    as_another = any("Canada" in row for view in looked_up for row in view.get("rows") or [] if "Toronto General Hospital" in row)
    named = (lacked.get("unmatched") or {}).get("names") or []
    if as_another or looked_up and "Toronto General Hospital" not in named and rows_of(lacked) != [["8"]]:
        fails.append(f"Toronto General Hospital was counted as another hospital: {rows_of(lacked)} unmatched={named}")
    by_country = served(schema, R.serve, [BANKS], "total deposits by country", schema)
    grouped = sorted(rows_of(by_country))
    print(f"total deposits by country -> {grouped}")
    if grouped != [["France", "550"], ["Germany", "700"], ["Switzerland", "1550"], ["United Kingdom", "500"],
                   ["United States", "1200"]]:
        fails.append(f"total deposits by country: got {grouped}")
    # The grain the total is computed per is recorded in the calculation evidence.
    grain = [branch.get("grouping") for branch in (by_country.get("computation") or {}).get("branches") or []]
    if grain != [[{"table": "deposits", "column": f"bank{ARROW}country"}]]:
        fails.append(f"total deposits by country: the grain is not recorded: {grain}")
    # Negative: no bank is in Asia, so no figure that counts the others stands without a warning. That none is there is
    # said by the retry's word that the sheet cannot answer it, by a mark that it is wrong (likely or very likely, with its
    # Retry), or by the retry's total over the banks in Asia, which is 0 or nothing (DECISIONS.md, 2026-12-27: that no line
    # is so is an answer).
    asia = served(schema, R.serve, [BANKS], "total deposits for banks in Asia", schema)
    marked = (asia.get("check") or {}).get("level") in ("likely_wrong", "very_likely_wrong")
    if not (asia.get("clarify") or marked) and rows_of(asia) not in ([], [["0"]], [["None"]]):
        fails.append(f"total deposits for banks in Asia answered {rows_of(asia)}, which counts banks that are not there")
    # Negative: a country column of the upload answers "which country" as own data, not the bank's country.
    branches = {"name": "branches", "columns": ["bank", "country", "deposits"], "rows": [
        ["UBS", "Germany", 900], ["Credit Suisse", "Switzerland", 650], ["Deutsche Bank", "Germany", 700]]}
    own = served(schema, R.serve, [branches], "which country has the most deposits?", schema)
    print(f"own country column -> {rows_of(own)} model={(own.get('model') or '')[:40]}")
    if not rows_of(own) or rows_of(own)[0][0] != "Germany":
        fails.append(f"an uploaded country column lost to the bank's world country: {rows_of(own)} "
                     f"model={own.get('model')}")

    print("\n" + ("PASS — non-geo links over pre-synchronized facts work" if not fails
                  else "FAIL:\n  " + "\n  ".join(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
