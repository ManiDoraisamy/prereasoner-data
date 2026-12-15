"""EXPANDED geo test suite (LIVE world Postgres). Covers what the request's links reach in the knowledgebase, end to
end through the served entry (KnowledgeReasoner.serve), with ORACLE-checked expectations computed directly off the
live `knowledgebase` schema (so the numbers are derived, not hard-coded guesses):

  (B) Big cities by POPULATION — "top N cities by population", a population the links reach.
  (C) Canonical regressions    — France->sum, Europe->2-hop continent, conversions, grouped totals.
  (D) Delegation sanity, (E) and (F) concurrency.

The (B) ORACLE is recomputed here in SQL from the SAME live tables the serve path reads, then the served answer is
checked against it. A cold database round-trip can be slow on first hit -> per-call retry with backoff.

  Needs a synced world Postgres (docker-compose + db/sync) and KB_PG_* env vars set.
  python -m tests.test_geo
"""
from __future__ import annotations

import os
import re
import sys
import time
from decimal import Decimal

P, F = 0, 0


def exact(value):
    return Decimal(str(value))


def badged(response, source, operation=None):
    """(view, position) of the first view of ``response``'s trail with a column badged as ``source``'s, by
    ``operation`` where one is given (the trail names and badges what the reading reads: engine/tables.py StoreNames),
    or (None, None). A conversion's trail shows each line's rate on an exchange rates sheet ("knowledgebase lookup")
    before the calculated sheet's converted amount ("amount × rate", CONVERTED): the converted amount is the second
    (the trail as a person builds it, 2026-12-15; the first ECB column read was the rate after it)."""
    for view in (response or {}).get("views") or []:
        for at, record in enumerate(view.get("column_provenance") or []):
            if isinstance(record, dict) and record.get("source") == source and operation in (None, record.get("operation")):
                return view, at
    return None, None


ECB = "European Central Bank"
CONVERTED = "amount × rate"     # a converted amount's badge (engine/tables.py StoreNames), the rate's "knowledgebase lookup"
WARN = []


def ok(name, cond, detail=""):
    global P, F
    if cond:
        P += 1
        print(f"  PASS  {name}", flush=True)
    else:
        F += 1
        print(f"  FAIL  {name}  {detail}", flush=True)
    return bool(cond)


def warn(name, detail=""):
    """A data-quality / known-bug observation: recorded + printed, but does NOT fail the suite (these are the
    things to FIX in the serve code, reported separately — the test's job is to surface them, not gate on them)."""
    WARN.append((name, detail))
    print(f"  WARN  {name}  {detail}", flush=True)


def _retry(fn, tries=3, base=4.0):
    """A cold first DB round-trip can be slow; retry a serve call a few times before giving up."""
    last = None
    for i in range(tries):
        try:
            r = fn()
            if r is not None:
                return r
        except Exception as e:                                       # noqa: BLE001
            last = e
            print(f"    (retry {i + 1}/{tries} after error: {e!r})", flush=True)
        time.sleep(base * (i + 1))
    if last:
        print(f"    (gave up after {tries} tries: {last!r})", flush=True)
    return None


# --------------------------------------------------------------------------------------------------------------
# SQL ORACLES — recomputed live from the exact tables the serve path uses, so expectations are derived not guessed.
# --------------------------------------------------------------------------------------------------------------
HAVERSINE = ("6371*acos(greatest(-1,least(1, cos(radians(%s))*cos(radians(p.lat))*cos(radians(p.lng)-radians(%s))"
             "+sin(radians(%s))*sin(radians(p.lat)))))")


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def oracle_city_pop(cur, city):
    """Resolve a city cell -> qid (knowledgebase.words, is_primary then population), then its knowledgebase.Cities population. The
    exact pick() the compose/entity layers use for the population view stack. -> (qid, population) or (None, None)."""
    cur.execute("SELECT qid, is_primary, (props->>'population')::bigint FROM knowledgebase.\"words\" "
                "WHERE type='city' AND qid IS NOT NULL AND norm=%s", (_norm(city),))
    cands = cur.fetchall()
    if not cands:
        return None, None
    qid = sorted(cands, key=lambda x: (x[1] or 0, x[2] or 0), reverse=True)[0][0]
    cur.execute('SELECT population FROM knowledgebase."Cities" WHERE qid=%s', (qid,))
    r = cur.fetchone()
    return qid, (r[0] if r else None)


# --------------------------------------------------------------------------------------------------------------
def main():
    if not os.environ.get("KB_PG_PASSWORD"):
        print("KB_PG_PASSWORD not set — skipping (live world Postgres)")
        return
    from engine.knowledge import KnowledgeReasoner
    from engine.pg import _pg
    from regress.live_schema import live_schema, served
    sub = live_schema("GEO_TEST_SUB").name
    cn = _pg()
    cur = cn.cursor()

    # The demo fact table: 4 cities across France (Paris, Lyon), Germany (Berlin), Japan (Tokyo). amounts chosen so
    # France=180, Europe(France+Germany)=220 are distinctive and verifiable.
    CUST = {"name": "customers", "columns": ["name", "city", "amount"],
            "rows": [["Ada", "Paris", 100], ["Bob", "Lyon", 80], ["Eve", "Berlin", 40], ["Sam", "Tokyo", 50]]}

    # ONE instance (like production: the server loads a single KnowledgeReasoner). Each question builds its bridges in
    # its own database (engine/prepared.py), so two instances or two questions on one conversation never share one
    # (section E).
    wr = KnowledgeReasoner()

    # ============================================================ (B) Big cities by POPULATION ===================
    print("\n== (B) big cities by POPULATION ==", flush=True)
    # oracle: per-city population from knowledgebase.Cities (the table the view stack joins)
    citypop = {c: oracle_city_pop(cur, c)[1] for c in ["Paris", "Lyon", "Berlin", "Tokyo"]}
    ok("oracle: all demo cities have a population in knowledgebase.Cities",
       all(v is not None for v in citypop.values()), f"{citypop}")
    top3_oracle = [c for c, _ in sorted(citypop.items(), key=lambda kv: (kv[1] or -1), reverse=True)[:3]]

    # Through the served entry: the world layer registers the request's links (engine/knowledge.py _serve) before the
    # reader reads the question, and a population the links reach is what the reader's reading takes.
    rp = _retry(lambda: served(sub, wr.serve, [CUST], "top 3 cities by population", sub))
    if ok("population: serve returned a result", rp is not None):
        ans = (rp.get("result") or {}).get("rows") or []
        # population is a numeric world attribute -> a measure; the stack ranks by it. Pull the numeric column.
        def _nums(row):
            out = []
            for v in row:
                try:
                    out.append(float(str(v).replace(",", "")))
                except (ValueError, TypeError):
                    pass
            return out
        pops = [max(_nums(row)) for row in ans if _nums(row)]
        ok("population: ranking is descending", len(pops) >= 2 and pops == sorted(pops, reverse=True),
           f"pops={pops}")
        # the top city by population among the demo cities is Tokyo (14.26M) -> must lead the ranking
        lead_city = None
        for row in ans[:1]:
            for v in row:
                if str(v) in citypop:
                    lead_city = str(v)
        if lead_city is not None:
            ok("population: top city is the most populous demo city (Tokyo)",
               lead_city == top3_oracle[0], f"lead={lead_city} oracle_top={top3_oracle[0]}")
        else:
            warn("population: city label not surfaced in the answer rows (only the population number)",
                 f"cols={(rp.get('result') or {}).get('columns')}")
        # the population values must be the REAL knowledgebase.Cities numbers, not row counts (guards a 'population not synced'
        # / 'population column missing' regression where the stack would fall back to COUNT=1 per city).
        ok("population: values are real magnitudes, not 1-per-row counts",
           any(p and p > 1000 for p in pops), f"pops={pops}")

    # --- B2: "largest cities in France" — population ranking RESTRICTED by a world filter (France) ---
    rpf = _retry(lambda: served(sub, wr.serve, [CUST], "largest cities in France by population", sub))
    if rpf is not None:
        rows_fr = (rpf.get("result") or {}).get("rows") or []
        cities_fr = {str(v) for row in rows_fr for v in row if str(v) in citypop}
        if cities_fr:
            ok("population+filter: France ranking excludes non-France cities (Berlin/Tokyo)",
               cities_fr <= {"Paris", "Lyon"}, f"cities={cities_fr}")
        else:
            warn("population+filter: 'largest cities in France' did not surface city labels to verify the filter",
                 f"plan={rpf.get('plan')} model={rpf.get('model')}")
    else:
        warn("population+filter: 'largest cities in France by population' returned nothing", "")

    # ============================================================ (C) canonical regressions ======================
    print("\n== (C) canonical regressions ==", flush=True)

    # C1 France -> SUM (world join on qid + country=Q142 filter). Demo: Paris 100 + Lyon 80 = 180.
    rfr = _retry(lambda: served(sub, wr.serve, [CUST], "total amount in France", sub))
    if ok("France: serve returned a result", rfr is not None):
        fr = (((rfr.get("result") or {}).get("rows") or [[None]])[0] or [None])[0]
        ok("France -> sum = 180 (Paris 100 + Lyon 80)", fr == 180, f"got={fr}")

    # C2 Europe -> 2-hop continent (city.country -> country.continent = Q46). Demo: Paris+Lyon+Berlin = 220 (Tokyo out).
    reu = _retry(lambda: served(sub, wr.serve, [CUST], "total amount in Europe", sub))
    if ok("Europe: serve returned a result", reu is not None):
        eu = (((reu.get("result") or {}).get("rows") or [[None]])[0] or [None])[0]
        ok("Europe -> 2-hop continent sum = 220 (France+Germany, Tokyo excluded)", eu == 220, f"got={eu}")

    # C2b function words never resolve as entities (regression: the embedding NN cleared the threshold on
    # "from" -> Belarus at 0.82, so "orders from Paris" grew a country=Q184 filter and answered a wrong 0
    # instead of the count). "from X" and "in X" must be the same question.
    got = {}
    for prep in ("from", "in"):
        rfp = _retry(lambda p=prep: served(sub, wr.serve, [CUST], f"how many customers {p} Paris", sub))
        got[prep] = (((rfp or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("'from Paris' counts like 'in Paris' (1 customer, never 0)",
       got["from"] == got["in"] == 1, f"got={got}")

    # C2b' a plain ROW COUNT over a city-linked sheet stays a scalar count (2026-09-14 regression,
    # three failure modes at once): (1) compose grouped by customer+country and its OWN injected
    # 'country' column made the world join "necessary" ('country'[:5] == the verb 'Count'), so a
    # 9-row breakdown shipped and Sonnet summed it; (2) the 'ID' in the 'order ID' column resolved
    # as Indonesia's ISO code -> country=Q252 -> count 0; (3) spreadsheet-medium words
    # ('rows'/'header'/'sheet'/'non-empty') read as dropped filters -> clarify. All three phrasings
    # must return ONE number from the engine.
    _SHEET = {"name": "customers", "columns": ["order ID", "customer", "city", "amount"],
              "rows": [[101, "Poirot", "Brussels", 38], [102, "Lupin", "Paris", 180],
                       [103, "Holmes", "London", 118], [104, "Bakshi", "Kolkata", 40]]}
    for cq in ("How many orders are in the current sheet?",
               "Count all non-empty Order ID rows below the header in the Customers sheet",
               "how many orders"):
        rcnt = _retry(lambda q=cq: served(sub, wr.serve, [_SHEET], q, sub))
        rows = ((rcnt or {}).get("result") or {}).get("rows") or []
        ok(f"row count stays a scalar 4 from the engine: {cq[:44]!r}",
           not (rcnt or {}).get("clarify") and len(rows) == 1 and len(rows[0]) == 1
           and int(rows[0][0]) == 4, f"result={(rcnt or {}).get('result')} clarify={(rcnt or {}).get('clarify')}"
           f" model={(rcnt or {}).get('model')}")

    # C2b conversion serve path with a test-local rate table. The clarify gate must not
    # reinterpret "US" as the country when exact `rate_to_usd` arithmetic realizes it. These requests are served
    # through the production entry (wr.serve, as engine/server.py serves them): it registers the request's links, so
    # the own-data path reads the sheet's rates through the key from the currency column (engine/prepared.py
    # MoneyLink.sheet_rates) and the knowledgebase's where the sheet states none.
    from engine.enrichment import ExplicitKeyEdge
    _ORD = {"name": "orders", "columns": ["order_id", "currency", "amount"],
            "rows": [[1, "EUR", 310], [2, "EUR", 210], [3, "GBP", 100], [4, "EUR", 95]]}
    _FX = {"name": "fx_rates", "columns": ["currency_code", "rate_to_usd"],
           "rows": [["USD", "1.0"], ["EUR", "1.08"], ["GBP", "1.27"]]}
    _FX_EDGE = ExplicitKeyEdge("orders", ("currency",), "fx_rates", ("currency_code",))
    rconv = _retry(lambda: served(sub, wr.serve, [_ORD, _FX], "total order amount in US dollars", sub,
                                    explicit_fks=(_FX_EDGE,)))
    conv = (((rconv or {}).get("result") or {}).get("rows") or [[None]])[0][0] if rconv else None
    ok("fx: total in USD converts to 791.2 (615 EUR*1.08 + 100 GBP*1.27), no clarify",
       bool(rconv) and not rconv.get("clarify")
       and exact(conv) == Decimal("791.20"),
       f"got={conv} clarify={(rconv or {}).get('clarify')}")

    # A target the uploaded sheet cannot express is COMPLETED from the knowledgebase — the uploaded
    # sheet wins where it overlaps (USD above), but it does not veto knowledge it does not cover,
    # exactly as a city sheet without population still reads population from the world tables.
    rkb = _retry(lambda: served(sub, wr.serve, [_ORD, _FX], "total order amount in euros", sub,
                                  explicit_fks=(_FX_EDGE,)))
    kb_value = (((rkb or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    # The served trail reads each amount in euros at the knowledgebase's ECB rates, badged as the European Central
    # Bank's (the request's links reach "amount → EUR"); the response's sql is the output stage's.
    calc, conv_i = badged(rkb, ECB, CONVERTED)
    ok("fx: EUR conversion is completed from knowledgebase ECB rates (USD-only sheet cannot veto)",
       bool(rkb) and not rkb.get("clarify") and exact(kb_value) > 0 and calc is not None,
       f"result={rkb}")

    # The conversion explains itself: a `calculated` view carries each row's amount beside the
    # exact rate it was multiplied by and that rate's PUBLICATION date, so the Result is just the
    # converted column summed — the one non-obvious arithmetic made checkable by eye.
    # the response crosses JSON boundaries (RTDB stream + HTTP envelope): a row value that
    # json.dumps rejects is a production 500, not a cosmetic issue — this exact miss shipped once.
    import json as _json
    try:
        _json.dumps(rkb.get("views") or [])
        views_serializable = True
    except TypeError:
        views_serializable = False
    ok("fx: the calculated view is JSON-serializable (wire format, not just in-process)",
       views_serializable, f"types={[[type(v).__name__ for v in (rkb.get('views') or [{}])[0].get('rows', [[]])[0]]]}")
    kb_views = rkb.get("views") or []
    # The trail holds each line's amount in euros, badged as the ECB's, before the total (each line's rate is the
    # connected workbook's, engine/program/connected.py Conversion; tests/test_connected.py checks it).
    ok("fx: knowledgebase conversion ships a view of each line's converted amount",
       calc is not None and bool(calc.get("rows")),
       f"views={[(v.get('label'), v.get('op')) for v in kb_views]}")
    if calc:
        total = sum((exact(r[conv_i]) for r in calc["rows"] if r[conv_i] not in ("", None)), Decimal(0))
        ok("fx: the Result equals the converted column summed",
           total == exact(kb_value), f"sum={total} result={kb_value}")

    # A target NEITHER the sheet NOR the ECB series ever published still declines with evidence.
    rkwd = _retry(lambda: served(sub, wr.serve, [_ORD, _FX], "total order amount in KWD", sub,
                                   explicit_fks=(_FX_EDGE,)))
    ok("fx: a target outside sheet AND knowledgebase coverage declines, never a number",
       bool(rkwd) and rkwd.get("clarify") is True and not rkwd.get("result"),
       f"result={rkwd}")

    rfilter = _retry(lambda: served(sub, wr.serve, [_ORD, _FX], "how many orders in EUR", sub,
                                      explicit_fks=(_FX_EDGE,)))
    filter_value = (((rfilter or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("fx: COUNT in EUR is a filter, not a conversion decline",
       bool(rfilter) and not rfilter.get("clarify") and filter_value == 3
       and (rfilter.get("currency") or {}).get("realization") == "currency_filter",
       f"result={rfilter}")

    _PRODUCTS = {"name": "products", "columns": ["product", "revenue"],
                 "rows": [["A", 100], ["B", 250]]}
    runits = _retry(lambda: served(sub, wr.serve, [_PRODUCTS], "total revenue in euros", sub))
    unit_value = (((runits or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("fx: no currency dimension treats EUR as a unit annotation",
       bool(runits) and not runits.get("clarify") and exact(unit_value) == 350
       and (runits.get("currency") or {}).get("realization") == "unit_annotation",
       f"result={runits}")

    # A currency the conversation states (engine/dataset_semantics.py: "This is in euros" on a sheet with no currency
    # column) is read in another at each line's own day's ECB rate. Option 1 removed the world route that converted it,
    # and the connected path skipped the column the claim adds: "what's in USD" was asked back, "I couldn't confirm
    # this amount in USD" (Chrome gate on formfacade-leads, 2026-12-13). The expectation reads the knowledgebase's rates.
    from engine import dataset_semantics
    _LEADS = {"name": "leads", "columns": ["submitted", "country", "budget"],
              "rows": [["2026-08-03", "Germany", 15000], ["2026-08-06", "France", 8000], ["2026-08-11", "Germany", 18000]]}
    cur.execute('SELECT "date"::text, MIN(rate_to_usd) FROM knowledgebase.exchange_rate WHERE currency_code = %s '
                'AND rate_to_usd IS NOT NULL AND "date"::text IN %s GROUP BY 1', ("EUR", ("2026-08-03", "2026-08-11")))
    eur_usd = {day: Decimal(str(value)) for day, value in cur.fetchall()}
    leads = {**_LEADS, "rows": [list(row) for row in _LEADS["rows"]]}
    dataset_semantics.apply([leads], [{"op": "set_measure_metadata", "table": "leads", "column": "budget",
                                       "metadata": {"currency": "EUR"},
                                       "basis": {"source": "conversation", "text": "this is in euros", "attested": True}}])
    rstated = _retry(lambda: served(sub, wr.serve, [leads], "total budget in Germany in USD", sub))
    stated = (((rstated or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    want = (Decimal(15000) * eur_usd.get("2026-08-03", Decimal(0)) + Decimal(18000) * eur_usd.get("2026-08-11", Decimal(0)))
    ok("fx: a currency the conversation states converts at each line's day's ECB rate, never asked back",
       len(eur_usd) == 2 and bool(rstated) and not rstated.get("clarify") and stated is not None
       and abs(exact(stated) - want) <= Decimal("0.01"),
       f"got={stated} want={want} clarify={(rstated or {}).get('clarify')} reason={(rstated or {}).get('reason')}")

    # A money column dated by date-times ("2026-08-03 10:15:00") is read at each line's day's rate: the request's
    # database loaded only the rates of cells that were a bare day, so a date-time named none, every line's rate was
    # missing and the total fell to what the as-of day's lines held (messy21, 2026-12-13: "how much did we make in
    # rupees" summed 124,219 where its rupee lines alone hold 4.3 million).
    _TIMED = {"name": "payments", "columns": ["paid at", "currency", "amount"],
              "rows": [["2026-08-03 10:15:00", "EUR", 100], ["2026-08-11 18:40:00", "GBP", 50], ["2026-08-11 09:05:00", "USD", 20]]}
    cur.execute('SELECT currency_code, "date"::text, MIN(rate_to_usd) FROM knowledgebase.exchange_rate WHERE '
                '((currency_code = %s AND "date"::text = %s) OR (currency_code = %s AND "date"::text = %s)) '
                'AND rate_to_usd IS NOT NULL GROUP BY 1, 2', ("EUR", "2026-08-03", "GBP", "2026-08-11"))
    timed_rates = {code: Decimal(str(value)) for code, _day, value in cur.fetchall()}
    rtimed = _retry(lambda: served(sub, wr.serve, [_TIMED], "total amount in USD", sub))
    timed = (((rtimed or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    want_timed = Decimal(100) * timed_rates.get("EUR", Decimal(0)) + Decimal(50) * timed_rates.get("GBP", Decimal(0)) + Decimal(20)
    ok("fx: a money column dated by date-times converts every line at its own day's ECB rate",
       len(timed_rates) == 2 and bool(rtimed) and not rtimed.get("clarify") and timed is not None
       and abs(exact(timed) - want_timed) <= Decimal("0.01"),
       f"got={timed} want={want_timed} clarify={(rtimed or {}).get('clarify')} reason={(rtimed or {}).get('reason')}")

    # C2c a conversion with a knowledgebase filter and automatically discovered uploaded FKs.
    _FX_CUSTOMERS = {"name": "customers", "columns": ["name", "city"],
                     "rows": [["Clouseau", "Paris"], ["Lupin", "Paris"], ["Holmes", "London"]]}
    _FX_ORDERS = {"name": "orders", "columns": ["customer", "currency", "amount"],
                  "rows": [["Clouseau", "EUR", 520], ["Lupin", "EUR", 450], ["Holmes", "GBP", 100]]}
    _FX_RATES = {"name": "illustrative fx rates", "columns": ["currency", "rate_to_usd"],
                 "rows": [["USD", "1.0"], ["EUR", "1.08"], ["GBP", "1.27"], ["INR", "0.012"]]}
    rconv_world = _retry(lambda: served(sub, wr.serve,
        [_FX_CUSTOMERS, _FX_ORDERS, _FX_RATES],
        "total amount in France in US dollars",
        sub,
    ))
    conv_world = (((rconv_world or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("fx+world: France total converts to 1047.6 USD through discovered joins, no clarify",
       bool(rconv_world) and not rconv_world.get("clarify")
       and exact(conv_world) == Decimal("1047.60"),
       f"got={conv_world} clarify={(rconv_world or {}).get('clarify')}")

    # A KNOWLEDGEBASE-rate conversion (no uploaded fx sheet — the live demo shape) is converted at the ECB's rates,
    # its trail on the wire.
    from engine.trace import request_stream
    slides = []

    def capture(node, value, merge=False):
        slides.append((node, value))

    # As engine/server.py serves: the trace context and serve's emit are the same stream.
    with request_stream(capture):
        rtrail = _retry(lambda: served(sub, wr.serve, [_FX_CUSTOMERS, _FX_ORDERS],
                                         "total amount in France in US dollars", sub, emit=capture))
    trail_value = (((rtrail or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("fx+world: knowledgebase-rate France total converts (ECB rate), no clarify",
       bool(rtrail) and not rtrail.get("clarify") and not rtrail.get("error")
       and exact(trail_value) > 0
       and (rtrail.get("currency") or {}).get("realization") == "converted",
       f"got={trail_value} error={(rtrail or {}).get('error')}")
    jrows = [row for view in (rtrail or {}).get("views") or [] for row in view.get("rows") or []]
    rate = next((row for row in (rtrail or {}).get("calculations") or () if row.get("specification") == "currency"), {})
    ok("fx+world: the conversion says it read each amount at its exchange rate",
       rate.get("status") == "satisfied" and rate.get("realization") == "converted", f"calculations={rate}")

    # A SINGLE uploaded sheet with a world filter must NOT show a 'combined' step (rule 3: a world
    # lookup is not a combine). This exact shape shipped as a pointless orders-copy 'combined' tab on 2026-09-06.
    _ONE = {"name": "orders", "columns": ["city", "currency", "amount"],
            "rows": [["Paris", "EUR", 310], ["Paris", "EUR", 210], ["London", "GBP", 100]]}
    rone = _retry(lambda: served(sub, wr.serve, [_ONE], "total amount in France in US dollars", sub))
    one_trail = [v.get("op") for v in (rone or {}).get("views") or []]
    ok("fx+world single sheet: no combined step, and the total is converted",
       "join" not in one_trail and ((rone or {}).get("currency") or {}).get("realization") == "converted",
       f"trail={[(v.get('op'), v.get('name')) for v in (rone or {}).get('views') or []]}")

    # The reported Europe-in-GBP failure selected the five London/GBP rows (810) and omitted
    # Brussels/Paris EUR rows. Geography scopes which rows belong; GBP is the output unit. Keep
    # non-European USD/INR rows as contrastive negatives and require a genuine FX conversion.
    _EU_ORDERS = {"name": "orders", "columns": ["city", "currency", "amount"], "rows": [
        ["London", "GBP", 118], ["London", "GBP", 95], ["London", "GBP", 72],
        ["London", "GBP", 340], ["London", "GBP", 185],
        ["Brussels", "EUR", 38], ["Brussels", "EUR", 64], ["Brussels", "EUR", 220],
        ["Paris", "EUR", 310], ["Paris", "EUR", 210], ["Paris", "EUR", 180],
        ["Paris", "EUR", 95], ["Paris", "EUR", 175],
        ["Burbank", "USD", 25], ["Burbank", "USD", 480],
        ["Kolkata", "INR", 40], ["Kolkata", "INR", 85],
    ]}
    # 'in GBP' is the wording that failed: the ISO code is also a cell value of the currency column,
    # so the own-value matcher read it as a second, row-level filter. 'British pounds' matches no cell
    # and always passed — it is the contrast, not the regression.
    for phrasing in ("total amount in Europe in GBP", "total amount in Europe in British pounds"):
        europe_gbp = _retry(lambda: served(sub, wr.serve, [_EU_ORDERS], phrasing, sub))
        europe_views = (europe_gbp or {}).get("views") or []
        europe_filtered = next((view for view in europe_views if view.get("op") == "filter"), {})
        europe_calculated, europe_at = badged(europe_gbp, ECB, CONVERTED)
        europe_amount = (((europe_gbp or {}).get("result") or {}).get("rows") or [[None]])[0][0]
        ok(f"[{phrasing}] fx+world Europe to GBP is a conversion, not a GBP source-currency filter",
           bool(europe_gbp) and not europe_gbp.get("clarify") and not europe_gbp.get("error")
           and (europe_gbp.get("currency") or {}).get("realization") == "converted"
           and europe_amount is not None
           and exact(europe_amount) > Decimal("810") and exact(europe_amount) < Decimal("2102"),
           f"result={europe_amount} currency={((europe_gbp or {}).get('currency') or {}).get('realization')}")
        # Europe keeps the 13 London, Brussels and Paris lines, never only the five GBP ones nor Burbank's or
        # Kolkata's: the filter reads the continent the city reaches, badged as Wikidata's.
        _wiki, continent_at = badged(europe_gbp, "Wikidata")
        ok(f"[{phrasing}] fx+world Europe scope includes London, Brussels and Paris, not only GBP rows",
           len(europe_filtered.get("rows") or []) == 13 and continent_at is not None
           and "Europe" in str(europe_filtered.get("label") or ""),
           f"label={europe_filtered.get('label')} rows={len(europe_filtered.get('rows') or [])}")
        ok(f"[{phrasing}] fx+world Europe scope materializes converted per-row amounts before totaling",
           europe_calculated is not None and len(europe_calculated.get("rows") or []) == 13,
           f"views={[(v.get('label'), v.get('op')) for v in europe_views]}")
        if europe_calculated is not None:
            converted_total = sum((exact(row[europe_at]) for row in europe_calculated["rows"]
                                   if row[europe_at] not in ("", None)), Decimal(0))
            ok(f"[{phrasing}] fx+world Europe result equals the sum of converted GBP row values",
               europe_amount is not None and converted_total == exact(europe_amount),
               f"converted_total={converted_total} result={europe_amount}")
        else:
            ok(f"[{phrasing}] fx+world Europe result equals the sum of converted GBP row values", False,
               "no view holds the converted amounts")

    # Contrast: a source currency named OUTSIDE the output-unit phrase is still a row filter, and a
    # COUNT 'in GBP' is a row selection. Neither may lose its GBP predicate.
    gbp_rows = _retry(lambda: served(sub, wr.serve, [_EU_ORDERS], "total amount of GBP orders in Europe", sub))
    gbp_total = (((gbp_rows or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("a source currency outside the unit phrase still filters (GBP orders in Europe = 810)",
       gbp_total is not None and exact(gbp_total) == Decimal("810"), f"result={gbp_total}")
    gbp_count = _retry(lambda: served(sub, wr.serve, [_EU_ORDERS], "how many orders in GBP", sub))
    counted = (((gbp_count or {}).get("result") or {}).get("rows") or [[None]])[0][0]
    ok("how many orders in GBP stays a GBP row filter (5)",
       counted is not None and exact(counted) == Decimal("5"), f"result={counted}")

    # An explicit conversion target is converted, never raw-summed. The shipped failure: 'total value for contracts in
    # Asia in US dollars' grounded Asia via continent, grouped by contract, and RAW-SUMMED JPY+KRW as bare numbers
    # while dropping 'in US dollars' (2026-09-06): a single converted scalar through the 2-hop continent filter.
    _CONTRACTS = {"name": "contracts", "columns": ["contract", "client", "country", "currency", "value"],
                  "rows": [["Service Agreement", "Acme GmbH", "Germany", "EUR", 12000],
                           ["License", "Sakura KK", "Japan", "JPY", 900000],
                           ["NDA", "Nimbus Inc", "United States", "USD", 5000],
                           ["Maintenance", "Ganga Ltd", "India", "INR", 400000],
                           ["License", "Han Solutions", "South Korea", "KRW", 3000000]]}
    asia_stream = []
    rasia = _retry(lambda: served(sub, wr.serve, [_CONTRACTS], "total value for contracts in Asia in US dollars", sub,
                                    emit=lambda node, value: asia_stream.append((node, value))))
    asia_rows = ((rasia or {}).get("result") or {}).get("rows") or []
    ok("fx+world+2hop: an Asia conversion is converted",
       ((rasia or {}).get("currency") or {}).get("realization") == "converted",
       f"model={(rasia or {}).get('model')} currency={(rasia or {}).get('currency')}")
    ok("fx+world+2hop: one converted scalar (never a raw mixed-currency sum)",
       len(asia_rows) == 1 and len(asia_rows[0]) == 1 and exact(asia_rows[0][0]) > 0
       and exact(asia_rows[0][0]) != Decimal("4300000"),   # 900000+400000+3000000 raw-added
       f"rows={asia_rows}")
    asia_trail = [v.get("op") for v in (rasia or {}).get("views") or []]
    # The STREAMED trail must equal the RETURNED trail. A refused build once streamed its raw
    # mixed-currency stack live; the browser painted it over the delegate's converted answer, so the
    # calculated sheet vanished from the workbook while the number was right (2026-09-06).
    streamed = {}
    for node, value in asia_stream:                          # last write per views/<i> node wins, like RTDB
        if node.startswith("views/") and isinstance(value, dict):
            streamed[node] = value.get("op")
    streamed_ops = [op for _n, op in sorted(streamed.items(), key=lambda kv: int(kv[0].split("/")[1]))]
    ok("fx+world+2hop: the streamed trail equals the returned trail (no ghost stack)",
       streamed_ops in ([], asia_trail), f"streamed={streamed_ops} returned={asia_trail}")
    try:
        _json.dumps((rtrail or {}).get("views") or [])
        trail_serializable = True
    except TypeError:
        trail_serializable = False
    ok("fx+world: the full trail is JSON-serializable (wire format)", trail_serializable,
       f"types={[[type(v).__name__ for v in row] for row in jrows[:1]]}")
    # What the knowledgebase gives the reading is badged in its trail: each amount in US dollars as the European
    # Central Bank's (France may be read as the sheet's own Paris or as the country its cities reach).
    ok("fx+world: the converted path badges what the knowledgebase gives (the ECB rate)",
       badged(rtrail, ECB)[0] is not None,
       f"provenance={[v.get('column_provenance') for v in (rtrail or {}).get('views') or []]}")

    # C4: a BARE "top 3 cities" is the top 3 by amount (Paris/Lyon/Tokyo, Berlin excluded).
    rtopn = _retry(lambda: served(sub, wr.serve, [CUST], "top 3 cities", sub))
    if rtopn is not None:
        rows = (rtopn.get("result") or {}).get("rows") or []
        cities = {str(c).strip().lower() for r in rows for c in r}
        ok("composite: 'top 3 cities' returns the top 3 by amount (Paris/Lyon/Tokyo, Berlin excluded)",
           len(rows) == 3 and {"paris", "lyon", "tokyo"} <= cities and "berlin" not in cities, f"rows={rows}")
    # Europe is no value of the upload: the reader reads it through the continent the links reach, keeps Europe's
    # cities and totals each.
    reubc = _retry(lambda: served(sub, wr.serve, [CUST], "total amount in Europe by city", sub))
    if reubc is not None:
        rowsb = sorted([str(r[0]), exact(r[1])] for r in (reubc.get("result") or {}).get("rows") or [])
        ok("composite: 'total amount in Europe by city' keeps Europe and totals by city",
           rowsb == [["Berlin", 40], ["Lyon", 80], ["Paris", 100]], f"rows={rowsb}")

    # ============================================================ (D) delegation sanity ==========================
    print("\n== (D) delegation sanity ==", flush=True)
    rd = served(sub, wr.serve, [CUST], "total amount in France", sub)
    dv = (((rd.get("result") or rd.get("answer") or {}).get("rows") or [[None]])[0] or [None])[0]
    ok("delegate: KnowledgeReasoner passes the France aggregate through unchanged (=180)", dv == 180, f"got={dv}")

    # ============================================================ (E) CONCURRENCY — no bridge deadlock ===========
    # Regression guard. Two service instances handling concurrent requests for the SAME conversation (the normal
    # multi-tab / cold-start-retry case) used to wedge each other on its PostgreSQL bridge tables (833s measured).
    # Bridges are now built in each request's own database (engine/prepared.py), and _rconn() stays autocommit (no
    # idle-in-transaction). Here we build a SECOND independent instance (its own connection set) and fire the
    # world-join serve from BOTH concurrently against the same conversation; a hang would make a thread exceed the
    # join timeout -> FAIL (not a silent hang).
    print("\n== (E) concurrency: two instances, same sub, no deadlock ==", flush=True)
    import threading

    def _world_pids():
        """pids of the backends currently connected to the world DB (so we can diff and only judge the connections
        THIS test creates — pg_stat_activity is global, so stale/foreign sessions must not pollute the assertion)."""
        cur.execute("SELECT pid FROM pg_stat_activity WHERE datname='world'")
        return {r[0] for r in cur.fetchall()}

    base_pids = _world_pids()                                    # baseline: everything alive BEFORE instance B / the race
    t1 = time.time()
    print("  building a 2nd KnowledgeReasoner instance (own connection set)…", flush=True)
    wr_b = KnowledgeReasoner()                                      # instance B: separate _rconn, separate bridge writer
    print(f"    built in {time.time() - t1:.0f}s", flush=True)
    results, errors = {}, {}

    def _hit(tag, inst):
        try:
            for _ in range(2):                                  # a few rounds to widen the race window on the bridge
                r = served(sub, inst.serve, [CUST], "total amount in France", sub)
                results[tag] = (((r.get("result") or {}).get("rows") or [[None]])[0] or [None])[0]
        except Exception as e:                                   # noqa: BLE001
            errors[tag] = repr(e)

    th = [threading.Thread(target=_hit, args=("A", wr), daemon=True),
          threading.Thread(target=_hit, args=("B", wr_b), daemon=True)]
    for t in th:
        t.start()
    for t in th:
        t.join(timeout=120)                                     # generous warm-serve budget; a real deadlock blocks 800s+
    alive = [t for t in th if t.is_alive()]
    ok("concurrency: both instances completed (no deadlock / no hang)", not alive and not errors,
       f"alive={len(alive)} errors={errors}")
    ok("concurrency: both got the correct France sum (=180) under concurrent same-sub load",
       results.get("A") == 180 and results.get("B") == 180, f"results={results}")
    # None of the connections THIS test created (instance B's set + the new ones from the race) may be left
    # 'idle in transaction' — that lock-holding state is exactly what the deadlock came from. Diff against the
    # baseline so unrelated/stale backends (other sessions, pg_stat_activity is global) don't pollute the check.
    cur.execute("SELECT pid, left(regexp_replace(query,E'\\\\s+',' ','g'),60) FROM pg_stat_activity "
                "WHERE datname='world' AND state='idle in transaction'")
    new_idle = [(p, q) for p, q in cur.fetchall() if p not in base_pids]
    ok("concurrency: no NEW connection left 'idle in transaction' (autocommit holds no locks)", not new_idle,
       f"new_idle_in_transaction={new_idle}")

    # ============================================================ (F) CONCURRENCY — one planner, two conversations
    # Questions run in parallel on the ONE KnowledgeReasoner the server loads (DECISIONS.md, "Questions run in parallel
    # and the engine scales out"). Two conversations upload a table of the same name with different rows and ask the
    # same question at the same moment, three times: each must get its own total. With the conversation schema on the
    # shared planner, one request uploaded into, and computed over, the other's conversation.
    print("\n== (F) concurrency: one planner, two conversations at once ==", flush=True)
    sub_b = live_schema("GEO_TEST_SUB_B").name
    CUST_B = {"name": "customers", "columns": ["name", "city", "amount"],
              "rows": [["Ines", "Paris", 7], ["Jon", "Marseille", 5], ["Kai", "Munich", 30]]}
    totals, failures = {"A": [], "B": []}, {}
    meet = threading.Barrier(2, timeout=120)

    def _ask(tag, schema, table):
        try:
            for _ in range(3):
                meet.wait()                                     # both questions start together, every round
                r = served(schema, wr.serve, [table], "total amount in France", schema)
                totals[tag].append((((r.get("result") or {}).get("rows") or [[None]])[0] or [None])[0])
        except Exception as e:                                   # noqa: BLE001
            failures[tag] = repr(e)

    th = [threading.Thread(target=_ask, args=("A", sub, CUST), daemon=True),
          threading.Thread(target=_ask, args=("B", sub_b, CUST_B), daemon=True)]
    for t in th:
        t.start()
    for t in th:
        t.join(timeout=600)
    ok("one planner, two conversations: both completed", not [t for t in th if t.is_alive()] and not failures,
       f"failures={failures}")
    ok("one planner, two conversations: each got its own France total every round (180 and 12)",
       totals["A"] == [180] * 3 and totals["B"] == [12] * 3, f"totals={totals}")

    cn.close()
    print(f"\n{P}/{P + F} passed" + ("" if not F else f"  ({F} FAILED)")
          + (f"  ({len(WARN)} warnings)" if WARN else ""), flush=True)
    if WARN:
        print("WARNINGS (data-quality / serve-code bugs to fix):", flush=True)
        for n, d in WARN:
            print(f"  - {n}: {d}", flush=True)
    sys.exit(1 if F else 0)


if __name__ == "__main__":
    main()
