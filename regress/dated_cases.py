"""Questions that say what day they are asked on ("How many orders came in last month? Today is Saturday, 2026-12-26."),
as a caller of the API with tables of its own ends them: which dates do they keep? Every workbook, name and amount is
invented, and every key is computed here from its rows, never from the engine.

The other development questions write no day, so none of them could show that "last month" was read as that month of any
year, and "this week" as two of the days its lines hold (2026-12-26). A case's ``family``:
  counted   a period counted from the day: last month, this week, in the last 7 days, overdue
  side      one side of such a period, or of a date: since last month, so far this month, before November 9
  beside    a month, a quarter or a day of a year it counts: in November last year
  nearest   a month, a quarter or a day written without its year: the one near the day it is asked on
  written   a date with its year, the day itself where it is asked about, or a month whatever its year
  grouped   the counted period's lines in groups, set beside another period's, or kept by something else too
  rows      the last or the first of the rows, which is no date
  none      it names no date: the day it is asked on is no condition on its rows
Read by regress/run_dev_decisions.py (--sets dated) as the API's client sends tables (CSV text); graded by
regress/eval_sets.py ``dated``."""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass

DAY = dt.timedelta(days=1)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ASKED_ON = (dt.date(2026, 12, 26), dt.date(2026, 3, 2))     # at a year's end, and where last month and last quarter are of two years
RENTED_ON = dt.date(2026, 12, 23)
NAMES = ("Asha Rao", "Ben Okafor", "Chen Wei", "Dina Haddad", "Elif Kaya", "Farid Aziz", "Grace Lim", "Hugo Marin", "Ines Duarte", "Jonas Berg", "Kaito Mori", "Lena Vogt", "Mina Rao",
         "Noor Said", "Omar Diaz", "Pia Lund", "Quinn Ash", "Rosa Vega", "Sami Hall", "Tara Nair", "Uma Cole", "Vera Novak", "Wes Park", "Ximena Paz", "Yara Bell", "Zane Ford")


@dataclass(frozen=True)
class Case:
    workbook: str
    question: str
    expected: tuple            # as regress/eval_sets.py dated grades it: regress/messy_cases.py's forms, and "names"
    family: str
    also: tuple = ()           # other right answers: a week from Sunday, a run of days that leaves the day itself out


# ---------------------------------------------------------------------------------------------------- the calendar
def _months(day: dt.date, n: int) -> dt.date:
    """The same day n months away, or that month's last."""
    at = day.year * 12 + day.month - 1 + n
    for number in range(day.day, 27, -1):
        try:
            return dt.date(at // 12, at % 12 + 1, number)
        except ValueError:
            continue
    return dt.date(at // 12, at % 12 + 1, day.day)


def _month(year: int, month: int) -> tuple[dt.date, dt.date]:
    return dt.date(year, month, 1), _months(dt.date(year, month, 1), 1) - DAY


def spans(today: dt.date) -> dict[str, tuple[dt.date, dt.date]]:
    """Each named period's first and last day, worked out here and not by the engine. A week begins on Monday."""
    first, year = today.replace(day=1), today.year
    quarter = dt.date(year, 3 * ((today.month - 1) // 3) + 1, 1)
    monday = today - today.weekday() * DAY
    return {"today": (today, today), "yesterday": (today - DAY, today - DAY), "tomorrow": (today + DAY, today + DAY),
            "this week": (monday, monday + 6 * DAY), "last week": (monday - 7 * DAY, monday - DAY), "next week": (monday + 7 * DAY, monday + 13 * DAY),
            "this month": (first, _months(first, 1) - DAY), "last month": (_months(first, -1), first - DAY), "next month": (_months(first, 1), _months(first, 2) - DAY),
            "this quarter": (quarter, _months(quarter, 3) - DAY), "last quarter": (_months(quarter, -3), quarter - DAY),
            "this year": (dt.date(year, 1, 1), dt.date(year, 12, 31)), "last year": (dt.date(year - 1, 1, 1), dt.date(year - 1, 12, 31)),
            "in the last 7 days": (today - 6 * DAY, today), "in the last 30 days": (today - 29 * DAY, today), "in the past two weeks": (today - 13 * DAY, today),
            "in the last 3 months": (_months(today, -3) + DAY, today), "in the last 90 days": (today - 89 * DAY, today),
            "in the past six months": (_months(today, -6) + DAY, today), "in the last 5 years": (_months(today, -60) + DAY, today),
            "in the next 14 days": (today, today + 13 * DAY), "in the next 3 days": (today, today + 2 * DAY),
            "before today": (dt.date.min, today - DAY), "from today on": (today, dt.date.max)}


def loose(today: dt.date, name: str) -> list[tuple[dt.date, dt.date]]:
    """The other spans a person would call that period: a week from Sunday, a run of days without the day itself or with
    one day more."""
    first, last = spans(today)[name]
    if name in ("this week", "last week", "next week"):
        sunday = today - ((today.weekday() + 1) % 7) * DAY + {"this week": 0, "last week": -7, "next week": 7}[name] * DAY
        return [(sunday, sunday + 6 * DAY)]
    if name.startswith(("in the last", "in the past")):
        return [(first - DAY, last), (first - DAY, last - DAY)]
    if name.startswith("in the next"):
        return [(first, last + DAY), (first + DAY, last + DAY)]
    return []


# --------------------------------------------------------------------------------------------------- the workbooks
def _spread(rng: random.Random, today: dt.date, n: int, back: int) -> list[dt.date]:
    """n days up to today, half of them within 40 days of it, with one in this month and one in the last of a year before."""
    out = [today + rng.randint(-(40 if rng.random() < 0.5 else back), 0) * DAY for _ in range(n)]
    first = today.replace(day=1)
    out[:6] = [_months(today, -12), _months(first, -13) + 9 * DAY, today, today - DAY, _months(first, -1) + 11 * DAY, _months(first, -1) + 3 * DAY]
    return out


def _books(today: dt.date) -> dict[str, dict[str, list[list]]]:
    """Five workbooks around ``today``, {name: {tab: rows with their header}}: a bakery's orders with a line for each item
    (a time beside each day, as a form writes its responses), a support desk's tickets, invoices dated as an American
    sheet dates them, a clinic's appointments with the day of the week beside each, and staff hired over ten years."""
    rng = random.Random(7)
    iso, american = dt.date.isoformat, lambda day: f"{day.month}/{day.day}/{day.year}"
    orders, items = [], []
    for at, day in enumerate(sorted(_spread(rng, today, 34, 420))):
        slot = day + rng.randint(0, 5) * DAY if day < today - 6 * DAY else today + rng.randint(-1, 16) * DAY
        orders.append([f"b{at + 1:02d}", str(at + 1), f"{iso(day)} {rng.randint(8, 19):02d}:{rng.randint(0, 59):02d}", rng.choice(("Requested", "Completed", "Out for delivery")), NAMES[at % 26],
                       rng.choice(("Hill Street", "Old Town", "Riverside")), f"{iso(slot)} {rng.randint(9, 17):02d}:00", rng.choice(("Paid", "Paid", "Pending"))])
        for _ in range(rng.randint(1, 3)):
            product, price = rng.choice((("Sourdough loaf", 6.5), ("Baguette", 3.0), ("Birthday cake", 20.0), ("Muffin box", 5.0), ("Coffee", 4.0)))
            quantity = rng.randint(1, 12)
            items.append([orders[-1][0], product, f"{price:g}", str(quantity), f"{price * quantity:g}"])
    tickets = []
    for at, day in enumerate(sorted(_spread(rng, today, 44, 420))):
        closed = day + rng.randint(0, 20) * DAY
        tickets.append([f"T-{at + 101}", iso(day), iso(closed) if closed <= today and rng.random() < 0.85 else "", rng.choice(("High", "Medium", "Low")), rng.choice(("Mina", "Omar", "Pia", "Sami")),
                        f"{rng.randint(2, 40) / 2:g}"])
    invoices = []
    for at, day in enumerate(sorted(_spread(rng, today, 40, 400))):
        due = day + rng.choice((14, 30, 30, 45)) * DAY
        invoices.append([f"INV-{at + 501}", rng.choice(("Northwind", "Contoso", "Fabrikam", "Tailspin", "Litware")), american(day), american(due), str(rng.randint(12, 400) * 5), "Yes" if due < today and rng.random() < 0.75 else "No"])
    when = sorted(today + rng.randint(-45, 45) * DAY for _ in range(38)) + [today, today, today + DAY]
    visits = [[NAMES[at % 26], iso(day), WEEKDAYS[day.weekday()], rng.choice(("Checkup", "Cleaning", "X-ray")), str(rng.choice((40, 60, 85, 120)))] for at, day in enumerate(when)]
    hired = sorted(today - rng.randint(5, 3600) * DAY for _ in range(26))
    hired[-3:] = _months(today, -14), today - 100 * DAY, today - 20 * DAY
    staff = [[NAMES[at], iso(day), rng.choice(("Kitchen", "Sales", "Delivery")), str(rng.randint(28, 90) * 1000), rng.choice(WEEKDAYS), str(rng.choice((12, 26, 7, 30)))] for at, day in enumerate(sorted(hired))]
    return {"bakery": {"responses": [["Response ID", "No.", "Submitted at", "Status", "Name", "Area", "Pick-up slot", "Payment"], *orders],
                       "line_items": [["Response ID", "Product", "Price", "Quantity", "Amount"], *items]},
            "desk": {"Tickets": [["Ticket", "Opened", "Closed", "Priority", "Agent", "Hours"], *tickets]},
            "billing": {"Invoices": [["Invoice", "Customer", "Issued", "Due date", "Amount", "Paid"], *invoices]},
            "clinic": {"Appointments": [["Patient", "Date", "Day", "Service", "Fee"], *visits]},
            "staff": {"Staff": [["Name", "Hired", "Department", "Salary", "Day off", "Office"], *staff]}}


def _rentals(seed: int, days) -> dict[str, list[list]]:
    """A rental shop's pick-ups around RENTED_ON: ``days`` of the seed's own numbers."""
    rng = random.Random(seed)
    return {"Rentals": [["No.", "Vehicle", "Pick-up date", "Fee"],
                        *([f"V-{100 + at}", rng.choice(("Van", "Truck", "Bike")), day.isoformat(), str(rng.randint(20, 400))] for at, day in enumerate(sorted(days(rng))))]}


def _some_days_twice(rng: random.Random) -> list[dt.date]:
    return [*(RENTED_ON + rng.randint(-75, 45) * DAY for _ in range(40)), RENTED_ON, RENTED_ON, RENTED_ON - DAY,
            *map(dt.date.fromisoformat, ("2026-12-18", "2026-12-18", "2026-11-20", "2025-12-18", "2025-11-12", "2025-11-20", "2025-12-28", "2026-01-09", "2026-01-22", "2025-10-06", "2025-08-06",
                                         "2026-08-09", "2026-09-09"))]


def _each_day_once(rng: random.Random) -> set[dt.date]:
    return {*(RENTED_ON + rng.randint(-75, 45) * DAY for _ in range(60)), RENTED_ON, RENTED_ON - DAY, RENTED_ON + DAY, *map(dt.date.fromisoformat, ("2025-12-20", "2025-11-12", "2025-12-28"))}


WORKBOOKS = {**{f"{name} {today}": tabs for today in ASKED_ON for name, tabs in _books(today).items()},
             "rentals": _rentals(5, _some_days_twice), "rentals, a day a line": _rentals(11, _each_day_once)}


# --------------------------------------------------------------------------------------------------------- the keys
class _Tab:
    """One tab's rows, and what a key is computed with."""

    def __init__(self, workbook: str, tab: str, rows: list[dict] | None = None):
        head, *data = WORKBOOKS[workbook][tab]
        self.workbook, self.tab = workbook, tab
        self.rows = rows if rows is not None else [dict(zip(head, row)) for row in data]

    def kept(self, test) -> "_Tab":
        return _Tab(self.workbook, self.tab, [row for row in self.rows if test(row)])

    def within(self, column: str, span, **held) -> "_Tab":
        first, last = span
        return self.kept(lambda row: (day := _day(row[column])) is not None and first <= day <= last and all(row[key] == value for key, value in held.items()))

    def count(self):
        return "scalar", len(self.rows)

    def total(self, column: str):
        return "scalar", round(sum(float(row[column]) for row in self.rows), 2)

    def mean(self, column: str):
        return "scalar", sum(float(row[column]) for row in self.rows) / len(self.rows)

    def high(self, column: str):
        return "scalar", max(float(row[column]) for row in self.rows)

    def groups(self, key, column: str | None = None, mean: bool = False):
        """{group: its lines, or the total or mean of its column}; ``key``: a column, or what a line's group is."""
        lines: dict[str, list[float]] = {}
        for row in self.rows:
            lines.setdefault(row[key] if isinstance(key, str) else key(row), []).append(float(row[column]) if column else 1)
        return "groups", {name: round(sum(held) / (len(held) if mean else 1), 4) for name, held in lines.items()}

    def most(self, key, column: str | None = None):
        """The groups with the most lines, or the highest total of the column."""
        figures = self.groups(key, column)[1]
        return "names", sorted(name for name, figure in figures.items() if figure == max(figures.values()))

    def names(self, column: str):
        return "names", sorted({row[column] for row in self.rows})


def _day(text: str) -> dt.date | None:
    if "/" in text:
        month, day, year = map(int, text.split("/"))
        return dt.date(year, month, day)
    return dt.date.fromisoformat(text[:10]) if text else None


# -------------------------------------------------------------------------------------------------------- the cases
def cases() -> list[Case]:
    return [*(case for today in ASKED_ON for case in _around(today)), *_grouped(ASKED_ON[0]), *_rented(), *(case for today in ASKED_ON for case in _sided(today))]


def _around(today: dt.date) -> list[Case]:
    """The questions asked of the five workbooks on ``today``."""
    out: list[Case] = []
    span = spans(today)
    said = f"Today is {WEEKDAYS[today.weekday()]}, {today}."
    of = lambda book, tab: _Tab(f"{book} {today}", tab)     # noqa: E731

    def ask(book, family, question, figure, name=None, line="{q} " + said):
        """figure(span) -> the key over that span; name: the period, whose loose readings are right too."""
        expected = figure(span[name] if name else None)
        if expected[1] not in (None, [], {}):
            also = tuple(figure(other) for other in (loose(today, name) if name else ()))
            out.append(Case(f"{book} {today}", line.format(q=question), expected, family, also))

    orders, items = of("bakery", "responses"), of("bakery", "line_items")
    of_orders = lambda kept: items.kept(lambda row, ids={order["Response ID"] for order in kept.rows}: row["Response ID"] in ids)     # noqa: E731
    for name in ("today", "yesterday", "this week", "last week", "this month", "last month", "in the last 7 days", "in the last 30 days", "in the past two weeks", "this year", "last year",
                 "this quarter", "last quarter", "in the last 3 months"):
        ask("bakery", "counted", f"How many orders came in {name.removeprefix('in ')}?", lambda s: orders.within("Submitted at", s).count(), name)
    ask("bakery", "counted", "What is the total amount of the orders submitted last month?", lambda s: of_orders(orders.within("Submitted at", s)).total("Amount"), "last month")
    ask("bakery", "counted", "How many paid orders came in last month?", lambda s: orders.within("Submitted at", s, Payment="Paid").count(), "last month")
    ask("bakery", "counted", "How many orders came from each area last month?", lambda s: orders.within("Submitted at", s).groups("Area"), "last month")
    ask("bakery", "counted", "Which area had the most orders this month?", lambda s: orders.within("Submitted at", s).most("Area"), "this month")
    ask("bakery", "counted", "Who ordered yesterday?", lambda s: orders.within("Submitted at", s).names("Name"), "yesterday")
    for question, name in (("How many orders are for pick-up tomorrow?", "tomorrow"), ("How many orders have a pick-up slot next week?", "next week"),
                           ("How many orders have to be picked up in the next 3 days?", "in the next 3 days")):
        ask("bakery", "counted", question, lambda s: orders.within("Pick-up slot", s).count(), name)
    ask("bakery", "none", "How many orders are there?", lambda _: orders.count())
    ask("bakery", "none", "How many orders are paid?", lambda _: orders.kept(lambda row: row["Payment"] == "Paid").count())
    ask("bakery", "none", "What is the total amount of all orders?", lambda _: items.total("Amount"))
    ask("bakery", "none", "How many orders came from each area?", lambda _: orders.groups("Area"))

    tickets = of("desk", "Tickets")
    for name in ("yesterday", "last week", "this month", "last month", "in the last 30 days", "last quarter", "this year", "last year", "in the last 90 days"):
        ask("desk", "counted", f"How many tickets were opened {name}?", lambda s: tickets.within("Opened", s).count(), name)
    ask("desk", "counted", "How many tickets were closed last week?", lambda s: tickets.within("Closed", s).count(), "last week")
    ask("desk", "counted", "What is the average hours of the tickets opened this month?", lambda s: tickets.within("Opened", s).mean("Hours"), "this month")
    ask("desk", "counted", "How many high priority tickets were opened in the last 30 days?", lambda s: tickets.within("Opened", s, Priority="High").count(), "in the last 30 days")
    ask("desk", "counted", "How many tickets did each agent get last month?", lambda s: tickets.within("Opened", s).groups("Agent"), "last month")
    ask("desk", "counted", "What is the total hours of the tickets closed this year?", lambda s: tickets.within("Closed", s).total("Hours"), "this year")
    ask("desk", "counted", "Which tickets were opened today?", lambda s: tickets.within("Opened", s).names("Ticket"), "today")
    ask("desk", "counted", "How many tickets were opened more than 60 days ago?", lambda _: tickets.within("Opened", (dt.date.min, today - 61 * DAY)).count())
    ask("desk", "none", "How many tickets are high priority?", lambda _: tickets.kept(lambda row: row["Priority"] == "High").count())
    ask("desk", "none", "What is the average hours for each priority?", lambda _: tickets.groups("Priority", "Hours", mean=True))
    ask("desk", "none", "How many tickets are not closed?", lambda _: tickets.kept(lambda row: not row["Closed"]).count())
    first = _months(today.replace(day=1), -2)     # a month written out: the one before last
    last = _months(first, 1) - DAY
    ask("desk", "written", f"How many tickets were opened in {today.year - 1}?", lambda _: tickets.within("Opened", span["last year"]).count())
    ask("desk", "written", f"How many tickets were opened after {first}?", lambda _: tickets.within("Opened", (first + DAY, dt.date.max)).count())
    ask("desk", "written", f"How many tickets were opened between {first} and {last}?", lambda _: tickets.within("Opened", (first, last)).count())
    ask("desk", "written", f"How many tickets were opened in {first:%B %Y}?", lambda _: tickets.within("Opened", (first, last)).count())
    ask("desk", "nearest", f"How many tickets were opened in {first:%B}?", lambda _: tickets.within("Opened", (first, last)).count())

    invoices = of("billing", "Invoices")
    ask("billing", "counted", "How many unpaid invoices are overdue?", lambda s: invoices.within("Due date", s, Paid="No").count(), "before today")
    ask("billing", "counted", "What is the total amount of the unpaid invoices that are past due?", lambda s: invoices.within("Due date", s, Paid="No").total("Amount"), "before today")
    for name in ("next week", "in the next 14 days", "this month", "next month"):
        ask("billing", "counted", f"How many invoices are due {name}?", lambda s: invoices.within("Due date", s).count(), name)
    for name in ("last month", "last quarter", "this year", "last week"):
        ask("billing", "counted", f"What is the total amount of the invoices issued {name}?", lambda s: invoices.within("Issued", s).total("Amount"), name)
    ask("billing", "counted", "Which customer had the highest total amount issued last month?", lambda s: invoices.within("Issued", s).most("Customer", "Amount"), "last month")
    ask("billing", "none", "How many invoices are unpaid?", lambda _: invoices.kept(lambda row: row["Paid"] == "No").count())
    ask("billing", "none", "What is the average amount for each customer?", lambda _: invoices.groups("Customer", "Amount", mean=True))

    visits = of("clinic", "Appointments")
    for name in ("today", "tomorrow", "next week", "this week", "last month"):
        ask("clinic", "counted", f"How many appointments {'were there' if name == 'last month' else 'are there'} {name}?", lambda s: visits.within("Date", s).count(), name)
    ask("clinic", "counted", "How many appointments are there for each service next month?", lambda s: visits.within("Date", s).groups("Service"), "next month")
    ask("clinic", "counted", "What is the total fee of the appointments this week?", lambda s: visits.within("Date", s).total("Fee"), "this week")
    ask("clinic", "counted", "How many appointments are still to come?", lambda _: ("scalar", [visits.within("Date", (day, dt.date.max)).count()[1] for day in (today, today + DAY)]))
    ask("clinic", "counted", "Who has an appointment today?", lambda s: visits.within("Date", s).names("Patient"), "today")
    ask("clinic", "none", "How many appointments are on a Saturday?", lambda _: visits.kept(lambda row: row["Day"] == "Saturday").count())
    ask("clinic", "none", "How many appointments are there for each service?", lambda _: visits.groups("Service"))
    ask("clinic", "none", "What is the total fee of the X-ray appointments?", lambda _: visits.kept(lambda row: row["Service"] == "X-ray").total("Fee"))

    staff = of("staff", "Staff")
    for name in ("last year", "this year", "in the last 5 years", "in the past six months"):
        ask("staff", "counted", f"How many people were hired {name}?", lambda s: staff.within("Hired", s).count(), name)
    ask("staff", "counted", "What is the average salary of the people hired last year?", lambda s: staff.within("Hired", s).mean("Salary"), "last year")
    ask("staff", "counted", "Who was hired in the past six months?", lambda s: staff.within("Hired", s).names("Name"), "in the past six months")
    ask("staff", "none", "How many people have Sunday off?", lambda _: staff.kept(lambda row: row["Day off"] == "Sunday").count())
    ask("staff", "none", "How many people work in office 12?", lambda _: staff.kept(lambda row: row["Office"] == "12").count())
    ask("staff", "none", "What is the highest salary?", lambda _: staff.high("Salary"))
    ask("staff", "none", "How many people work in each department?", lambda _: staff.groups("Department"))

    # the day said another way
    ask("billing", "counted", "how many unpaid invoices are overdue?", lambda s: invoices.within("Due date", s, Paid="No").count(), "before today", f"As of {today}, {{q}}")
    ask("desk", "counted", "How many tickets were opened last month?", lambda s: tickets.within("Opened", s).count(), "last month", f"Today's date is {today.month}/{today.day}/{today.year}. {{q}}")
    ask("clinic", "counted", "How many appointments are there tomorrow?", lambda s: visits.within("Date", s).count(), "tomorrow", f"{{q}} (today is {today})")
    ask("staff", "counted", "How many people were hired this year?", lambda s: staff.within("Hired", s).count(), "this year", f"{{q}} Current date: {today}.")
    return out


def _grouped(today: dt.date) -> list[Case]:
    """Groupings, comparisons and sets within a counted period, and the last and the first of the rows."""
    out: list[Case] = []
    span = spans(today)
    of = lambda book, tab: _Tab(f"{book} {today}", tab)     # noqa: E731

    def ask(book, family, question, expected, *also):
        out.append(Case(f"{book} {today}", f"{question} Today is {WEEKDAYS[today.weekday()]}, {today}.", expected, family, also))

    orders, items, tickets, invoices, visits, staff = (of(*at) for at in (("bakery", "responses"), ("bakery", "line_items"), ("desk", "Tickets"), ("billing", "Invoices"), ("clinic", "Appointments"),
                                                                          ("staff", "Staff")))
    held = sorted(orders.rows, key=lambda row: row["Submitted at"])
    ask("bakery", "rows", "Who placed the last order?", ("names", [held[-1]["Name"]]))
    ask("bakery", "rows", "Who placed the most recent order?", ("names", [held[-1]["Name"]]))
    ask("bakery", "rows", "Who placed the first order?", ("names", [held[0]["Name"]]))
    ask("bakery", "rows", "Who placed the last 5 orders?", ("names", sorted({row["Name"] for row in held[-5:]})))
    ask("bakery", "rows", "When did the last order come in?", ("names", [held[-1]["Submitted at"]]), ("names", [held[-1]["Submitted at"][:10]]))
    newest = max(row["Opened"] for row in tickets.rows)
    ask("desk", "rows", "Which ticket was opened last?", ("names", [next(row["Ticket"] for row in tickets.rows if row["Opened"] == newest)]), tickets.kept(lambda row: row["Opened"] == newest).names("Ticket"))
    ask("staff", "rows", "Who are the last 3 people hired?", ("names", sorted(row["Name"] for row in sorted(staff.rows, key=lambda row: row["Hired"])[-3:])))
    in_period = lambda tab, column, name, **kept: tab.within(column, span[name], **kept)     # noqa: E731
    ask("bakery", "grouped", "How many orders came in each month this year?", in_period(orders, "Submitted at", "this year").groups(lambda row: row["Submitted at"][:7]))
    ask("desk", "grouped", "How many tickets were opened each month this year?", in_period(tickets, "Opened", "this year").groups(lambda row: row["Opened"][:7]))
    ask("bakery", "grouped", "Which day this month had the most orders?", in_period(orders, "Submitted at", "this month").most(lambda row: row["Submitted at"][:10]))
    ask("bakery", "grouped", "How many orders came in each day in the last 7 days?", in_period(orders, "Submitted at", "in the last 7 days").groups(lambda row: row["Submitted at"][:10]))
    ask("desk", "grouped", "Which agent opened the most tickets in the last 30 days?", in_period(tickets, "Opened", "in the last 30 days").most("Agent"))
    ask("desk", "grouped", "How many tickets per priority this month?", in_period(tickets, "Opened", "this month").groups("Priority"))
    ask("clinic", "grouped", "How many appointments on each day next week?", in_period(visits, "Date", "next week").groups("Date"), in_period(visits, "Date", "next week").groups("Day"))
    ask("billing", "grouped", "Total amount per customer for invoices issued this quarter?", in_period(invoices, "Issued", "this quarter").groups("Customer", "Amount"))
    now, before, year = (in_period(orders, "Submitted at", name).count()[1] for name in ("this month", "last month", "this year"))
    ask("bakery", "grouped", "How many more orders came in this month than last month?", ("scalar", now - before))
    ask("bakery", "grouped", "What share of this year's orders came in this month?", ("scalar", [now / year, 100 * now / year]))
    ask("desk", "grouped", "How many high priority tickets opened last month are still open?", in_period(tickets, "Opened", "last month", Priority="High", Closed="").count())
    ask("desk", "grouped", "Which tickets opened this month are not closed yet?", in_period(tickets, "Opened", "this month", Closed="").names("Ticket"))
    largest = in_period(invoices, "Issued", "this month")
    ask("billing", "grouped", "What is the largest invoice issued this month?", largest.high("Amount"), ("names", [max(largest.rows, key=lambda row: float(row["Amount"]))["Invoice"]]))
    sold = items.kept(lambda row, ids={order["Response ID"] for order in in_period(orders, "Submitted at", "this month").rows}: row["Response ID"] in ids)
    ask("bakery", "grouped", "Which product sold the most this month?", sold.most("Product", "Quantity"), sold.most("Product", "Amount"), sold.most("Product"))
    ask("clinic", "nearest", "How many appointments are there on Monday?", visits.within("Date", (dt.date(2026, 12, 28),) * 2).count(), visits.kept(lambda row: row["Day"] == "Monday").count())
    ask("clinic", "counted", "Who is coming tomorrow?", in_period(visits, "Date", "tomorrow").names("Patient"))
    ask("bakery", "counted", "How many orders came in over the weekend?", *(orders.within("Submitted at", (dt.date(2026, 12, first), dt.date(2026, 12, first + 1))).count() for first in (26, 19)))
    return out


def _rented() -> list[Case]:
    """The questions asked of the rentals on RENTED_ON: sides of a period, dates beside a year they count, and every date
    with its year and without."""
    out: list[Case] = []
    today, line = RENTED_ON, f" Today is {WEEKDAYS[RENTED_ON.weekday()]}, {RENTED_ON}."
    monday = today - today.weekday() * DAY
    ends = dt.date.min, dt.date.max

    def on(text: str) -> dt.date:
        return dt.date.fromisoformat(text)

    def ask(family, question, *keys, book="rentals", said=line):
        out.append(Case(book, question + said, keys[0], family, keys[1:]))

    once = _Tab("rentals, a day a line", "Rentals")
    n = lambda first=ends[0], last=ends[1]: once.within("Pick-up date", (first, last)).count()     # noqa: E731
    (november, november_ends), (december, december_ends) = _month(2026, 11), _month(2026, 12)
    for question, *keys in (("How many pick-ups are there since last month?", n(november), n(november, today), n(december)),
                            ("How many rentals were picked up before this week?", n(last=monday - DAY), n(last=monday - 2 * DAY)),
                            ("How many pick-ups up to yesterday?", n(last=today - DAY)),
                            ("How many pick-ups are left this month?", n(today, december_ends), n(today + DAY, december_ends)),
                            ("How many pick-ups so far this month?", n(december, today)),
                            ("How many pick-ups from tomorrow on?", n(today + DAY)),
                            ("How many pick-ups are after next week?", n(monday + 14 * DAY), n(monday + 13 * DAY)),
                            ("How many pick-ups by the end of next week?", n(last=monday + 13 * DAY), n(today, monday + 13 * DAY), n(last=monday + 12 * DAY), n(today, monday + 12 * DAY)),
                            ("How many pick-ups the week before last?", n(monday - 14 * DAY, monday - 8 * DAY), n(monday - 15 * DAY, monday - 9 * DAY)),
                            ("How many pick-ups were there two months ago?", n(*_month(2026, 10)), n(on("2026-10-23"), on("2026-10-23"))),
                            ("How many pick-ups last weekend?", n(monday - 2 * DAY, monday - DAY)),
                            ("How many pick-ups this coming weekend?", n(monday + 5 * DAY, monday + 6 * DAY)),
                            ("How many pick-ups last Friday?", n(monday - 3 * DAY, monday - 3 * DAY)),
                            ("How many pick-ups since Monday?", n(monday), n(monday, today), n(monday + DAY), n(monday + DAY, today)),
                            ("How many pick-ups this month and how many last month?", ("groups", {"2026-12": n(december, december_ends)[1], "2026-11": n(november, november_ends)[1]}))):
        ask("side", question, *keys, book="rentals, a day a line")

    rentals = _Tab("rentals", "Rentals")
    n = lambda first=ends[0], last=ends[1], **held: rentals.within("Pick-up date", (first, last), **held).count()     # noqa: E731
    ask("written", "How many pick-ups are on 2026-12-23?", n(today, today))
    ask("written", "How many pick-ups between 2026-12-10 and 2026-12-23?", n(on("2026-12-10"), today))
    ask("written", "How many pick-ups after 2026-12-23?", n(today + DAY))
    ask("beside", "How many pick-ups in November this year?", n(*_month(2026, 11)))
    ask("beside", "How many pick-ups in November last year?", n(*_month(2025, 11)))
    ask("beside", "How many pick-ups in January next year?", n(*_month(2027, 1)))
    ask("beside", "How many pick-ups in the third quarter of this year?", n(on("2026-07-01"), on("2026-09-30")))
    ask("beside", "How many pick-ups between October and November this year?", n(on("2026-10-01"), november_ends))
    ask("nearest", "How many pick-ups were there in November?", n(*_month(2026, 11)))
    ask("nearest", "How many van pick-ups were there in November?", n(*_month(2026, 11), Vehicle="Van"))
    ask("nearest", "How many pick-ups are booked for January?", n(*_month(2027, 1)))
    ask("side", "How many pick-ups since December 10?", n(on("2026-12-10")), n(on("2026-12-10"), today))
    ask("side", "How many pick-ups before November 20?", n(last=on("2026-11-19")))
    ask("side", "How many pick-ups between December 5 and December 18?", n(on("2026-12-05"), on("2026-12-18")))
    ask("nearest", "How many pick-ups in Q3?", n(on("2026-07-01"), on("2026-09-30")))
    ask("written", "How many pick-ups fell in a November, whatever the year?", ("scalar", n(*_month(2026, 11))[1] + n(*_month(2025, 11))[1]))
    ask("written", "Which month of the year has the most pick-ups?", ("names", ["December"]), ("names", ["12"]), ("names", ["2026-12"]))

    for day, wordings in (("2026-11-09", ("9 November", "November 9", "Nov 9", "9 Nov", "the 9th of November")), ("2026-12-18", ("December 18", "18 December", "Dec 18")),
                          ("2026-11-20", ("20 November", "Nov 20", "20 Nov")), ("2026-12-31", ("December 31",)), ("2027-01-11", ("11 January",)), ("2027-01-24", ("January 24th",))):
        for words in wordings:
            with_year = f"{words}, {day[:4]}" if not words[0].isdigit() and not words.startswith("the") else f"{words} {day[:4]}"
            ask("written", f"How many pick-ups on {with_year}?", n(on(day), on(day)), said="")
            ask("nearest", f"How many pick-ups on {words}?", n(on(day), on(day)))
    for words, day in (("November 9", "2026-11-09"), ("18 December", "2026-12-18")):
        ask("nearest", f"What is the total fee of the pick-ups on {words}?", rentals.within("Pick-up date", (on(day), on(day))).total("Fee"))
    ask("nearest", "Which vehicles are picked up on December 31?", rentals.within("Pick-up date", (on("2026-12-31"), on("2026-12-31"))).names("Vehicle"))
    ask("side", "How many pick-ups were before November 9?", n(last=on("2026-11-08")))
    ask("side", "How many pick-ups are after January 11?", n(on("2027-01-12")))
    ask("side", "How many pick-ups between November 9 and December 18?", n(on("2026-11-09"), on("2026-12-18")))
    ask("side", "How many pick-ups since December 1?", n(december), n(december, today))
    ask("side", "How many pick-ups until December 31?", n(last=december_ends), n(today, december_ends))
    ask("nearest", "How many pick-ups on 12/18?", n(on("2026-12-18"), on("2026-12-18")))
    ask("nearest", "How many pick-ups on the 9th?", n(on("2026-12-09"), on("2026-12-09")), n(on("2027-01-09"), on("2027-01-09")))
    # a day only the year before holds is asked of this year, and is that year's where the question counts it
    for words, year_before in (("August 6", "2025-08-06"), ("October 6", "2025-10-06"), ("November 12", "2025-11-12")):
        ask("nearest", f"How many pick-ups on {words}?", n(on(f"2026{year_before[4:]}"), on(f"2026{year_before[4:]}")))
        ask("beside", f"How many pick-ups on {words} last year?", n(on(year_before), on(year_before)))
    ask("beside", "How many pick-ups on 20 November last year?", n(on("2025-11-20"), on("2025-11-20")))
    ask("beside", "How many pick-ups on December 18 last year?", n(on("2025-12-18"), on("2025-12-18")))
    ask("beside", "How many pick-ups on December 18 this year?", n(on("2026-12-18"), on("2026-12-18")))
    return out


def _sided(today: dt.date) -> list[Case]:
    """One side of a day or a month a sheet's lines hold, with that one (since, until) and without it (after, before),
    each workbook's day in a writing of its own; and three questions a "since" or an "at least" makes no side of a date."""
    out: list[Case] = []
    said = f" Today is {WEEKDAYS[today.weekday()]}, {today}."
    ends = dt.date.min, dt.date.max
    for book, tab, column, asked, figure, written in (
            ("bakery", "responses", "Submitted at", "How many orders have come in", _Tab.count, lambda day: f"{day:%B} {day.day}, {day.year}"),
            ("desk", "Tickets", "Opened", "How many tickets have been opened", _Tab.count, dt.date.isoformat),
            ("billing", "Invoices", "Issued", "How much have we invoiced", lambda kept: kept.total("Amount"), lambda day: f"{day.month}/{day.day}/{day.year}"),
            ("staff", "Staff", "Hired", "How many people have joined", _Tab.count, lambda day: f"{day.day} {day:%B %Y}")):
        lines = _Tab(f"{book} {today}", tab)
        days = sorted({_day(row[column]) for row in lines.rows})
        day = days[-len(days) // 4]     # one the lines hold, so that with it and without it are two answers
        over = min(day, today.replace(day=1) - DAY)     # that day's month, or the last one that is over
        month, month_ends = _month(over.year, over.month)
        for words, first, last in ((f"since {written(day)}", day, ends[1]), (f"after {written(day)}", day + DAY, ends[1]), (f"until {written(day)}", ends[0], day), (f"before {written(day)}", ends[0], day - DAY),
                                   (f"since {month:%B %Y}", month, ends[1]), (f"after {month:%B %Y}", month_ends + DAY, ends[1]), (f"before {month:%B %Y}", ends[0], month - DAY)):
            out.append(Case(f"{book} {today}", f"{asked} {words}?{said}", figure(lines.within(column, (first, last))), "side"))
        if book == "desk":
            hours = lambda test: lines.kept(lambda row: test(float(row["Hours"]))).count()     # noqa: E731
            out.append(Case(f"desk {today}", f"Since {day:%B} {day.day} was a holiday, how many tickets were opened on that day?{said}", lines.within(column, (day, day)).count(), "nearest"))
            out.append(Case(f"desk {today}", f"How many tickets took at least 10 hours?{said}", hours(lambda held: held >= 10), "none"))
            out.append(Case(f"desk {today}", f"How many tickets took more than 10 hours?{said}", hours(lambda held: held > 10), "none"))
    return out
