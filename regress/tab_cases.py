"""Questions on small workbooks of several tabs, each asked with one tab open: which tab does a question ask about? Every
workbook, name and amount is invented, and every key is computed here from its rows, never from the engine.

The other development questions are asked with the tab they were written on in view, so none of them can show a question
about another tab answered from the open one ("What is the total amount?" with Orders open added up its Revenue, and the
only Amount stands on Q1/Q2; 2026-12-25). A case's ``family``:
  other   the question writes a column, or a value, that only another tab has
  named   it names another tab
  alike   several tabs could answer it alike: the open one is asked
  own     it asks about the open tab in its own terms
  word    a word it uses for its calculation, or in passing, is another tab's header: the open tab is asked
Read by regress/run_dev_decisions.py (--sets tabs) as the Google Sheets sidebar sends a workbook, graded by
regress/messy_cases.py ``grade``."""
from __future__ import annotations

from dataclasses import dataclass

WORKBOOKS = {
    "orders": {"Orders (EU)": [["Order", "Region", "Revenue"], [1, "North", 400], [2, "South", 300], [3, "North", 100], [4, "East", 346.55]],
               "Q1/Q2": [["Item", "Amount"], ["Desk", 40], ["Lamp", 25], ["Chair", 10.41]]},
    "shop": {"Sales": [["Date", "Product", "Units", "Revenue"], ["2026-01-05", "Coat", 3, 270], ["2026-01-09", "Hat", 10, 150], ["2026-02-11", "Coat", 1, 90], ["2026-02-20", "Scarf", 7, 140]],
             "Expenses": [["Date", "Category", "Amount"], ["2026-01-02", "Rent", 500], ["2026-01-15", "Ads", 120], ["2026-02-02", "Rent", 500], ["2026-02-18", "Power", 60]],
             "Staff": [["Name", "Role", "Salary"], ["Ana", "Clerk", 2100], ["Ben", "Manager", 3400], ["Cleo", "Clerk", 2200]]},
    "people": {"Employees": [["Employee", "Department", "Annual Salary"], ["Ira", "Finance", 61000], ["Joy", "Design", 72000], ["Kim", "Finance", 58000], ["Lou", "Support", 45000]],
               "Leave": [["Employee", "Type", "Days"], ["Ira", "Annual", 5], ["Joy", "Sick", 2], ["Kim", "Annual", 10], ["Lou", "Sick", 4]],
               "Budget": [["Department", "Budget"], ["Finance", 150000], ["Design", 90000], ["Support", 60000]]},
    "months": {"January": [["Customer", "Total"], ["Oak", 100], ["Pine", 250], ["Elm", 75]],
               "February": [["Customer", "Total"], ["Oak", 130], ["Pine", 90], ["Elm", 310]],
               "March": [["Customer", "Total"], ["Oak", 60], ["Pine", 40], ["Elm", 20]]},
    "stock": {"Inventory": [["SKU", "Warehouse", "Quantity"], ["A1", "Leeds", 40], ["B2", "York", 15], ["C3", "Leeds", 22]],
              "Purchases": [["PO", "Supplier", "Cost"], ["P-1", "Acme", 900], ["P-2", "Bolt", 350], ["P-3", "Acme", 410]],
              "Returns": [["SKU", "Reason", "Refund"], ["A1", "Broken", 30], ["C3", "Late", 45], ["A1", "Broken", 25]]},
    "school": {"Grades": [["Student", "Subject", "Score"], ["Max", "Math", 81], ["Nia", "Math", 92], ["Oli", "Art", 77], ["Pam", "Art", 88]],
               "Attendance": [["Student", "Absences"], ["Max", 3], ["Nia", 0], ["Oli", 6], ["Pam", 1]],
               "Fees": [["Student", "Paid", "Balance"], ["Max", 500, 100], ["Nia", 600, 0], ["Oli", 200, 400], ["Pam", 550, 50]]},
    "travel": {"Flights": [["Trip", "Airline", "Fare"], ["Rome", "Volo", 210], ["Oslo", "Norda", 180], ["Cairo", "Volo", 420]],
               "Hotels": [["Trip", "Hotel", "Nights", "Price"], ["Rome", "Sole", 3, 330], ["Oslo", "Fjord", 2, 260], ["Cairo", "Nile", 5, 475]]},
    "rent": {"Leases": [["Unit", "Tenant", "Rent"], ["1A", "Ada", 900], ["2B", "Bo", 1100], ["3C", "Cy", 750]],
             "Repairs": [["Unit", "Job", "Cost"], ["1A", "Boiler", 340], ["3C", "Door", 95], ["1A", "Paint", 210]],
             "Bills": [["Month", "Utility", "Charge"], ["Jan", "Water", 60], ["Jan", "Gas", 145], ["Feb", "Water", 58]]},
    "pay": {"Payroll": [["Worker", "Team", "Wages"], ["Gil", "Red", 1200], ["Hal", "Blue", 1350], ["Ivy", "Red", 990]],
            "Bonuses": [["Worker", "Bonus"], ["Gil", 100], ["Ivy", 250]],
            "Contracts": [["Worker", "Salary"], ["Gil", 30000], ["Hal", 34000], ["Ivy", 27000]]},
    "trade": {"Exports": [["Country", "Value"], ["Peru", 70], ["Chile", 45], ["Brazil", 120]],
              "Orders": [["Client", "Turnover"], ["Mill", 510], ["Nash", 430], ["Mill", 90]],
              "Invoices": [["Client", "Billed", "Status"], ["Mill", 300, "Paid"], ["Nash", 410, "Open"], ["Opal", 120, "Paid"]]},
    "clinic": {"Visits": [["Patient", "Doctor", "Minutes"], ["P1", "Ray", 20], ["P2", "Sue", 35], ["P3", "Ray", 15]],
               "Surgeries": [["Patient", "Surgeon", "Duration"], ["P1", "Tao", 90], ["P4", "Uma", 140]],
               "Beds": [["Ward", "Beds", "Occupied"], ["North", 20, 17], ["South", 12, 12]]},
    "fleet": {"Vans": [["Van", "Mileage"], ["V1", 42000], ["V2", 61000], ["V3", 18000]],
              "Trips": [["Van", "Driver", "Distance"], ["V1", "Kay", 120], ["V2", "Len", 340], ["V1", "Kay", 95]],
              "Fuel": [["Van", "Litres", "Total"], ["V1", 60, 96], ["V2", 75, 121.5], ["V3", 40, 64]]},
    "books": {"Library": [["Title", "Author", "Pages"], ["Dune Sea", "Ito", 310], ["Red Tide", "Kaur", 210], ["Low Sun", "Ito", 180]],
              "Loans": [["Title", "Reader", "Status"], ["Dune Sea", "Max", "Out"], ["Low Sun", "Nia", "Back"], ["Red Tide", "Max", "Out"]],
              "Members": [["Name", "City", "Status"], ["Max", "Bern", "Active"], ["Nia", "Genoa", "Lapsed"], ["Oli", "Bern", "Active"]]},
    "cafe": {"Orders": [["Drink", "Price"], ["Tea", 2], ["Latte", 4], ["Mocha", 5]],
             "Summary": [["Month", "Total", "Average", "Count"], ["Jan", 90, 3, 30], ["Feb", 120, 4, 30]],
             "Tips": [["Waiter", "Tip"], ["Al", 6], ["Bea", 11]]},
    "gym": {"Members": [["Member", "Fee"], ["Cat", 30], ["Dov", 45], ["Eli", 30]],
            "Classes": [["Class", "Number", "Highest"], ["Yoga", 12, 20], ["Spin", 9, 14]],
            "Lockers": [["Locker", "Name", "Deposit"], ["L1", "Cat", 10], ["L2", "Eli", 15]]},
    "target": {"Sales": [["Rep", "Revenue"], ["Fay", 700], ["Gus", 450]],
               "Targets": [["Rep", "Sales", "Bonus"], ["Fay", 800, 50], ["Gus", 400, 40]],
               "Visits": [["Rep", "Calls"], ["Fay", 31], ["Gus", 44]]},
    "farm": {"Harvest": [["Crop", "Tonnes"], ["Oats", 14], ["Rye", 9], ["Corn", 22]],
             "Prices": [["Crop", "Price per tonne"], ["Oats", 180], ["Rye", 160], ["Corn", 210]],
             "Costs": [["Crop", "Seed", "Labour", "Weight"], ["Oats", 300, 500, 14.5], ["Rye", 210, 420, 9.2], ["Corn", 640, 900, 22.6]]},
    "lab": {"Tests": [["Sample", "Result"], ["S1", 4.1], ["S2", 5.3], ["S3", 3.9]],
            "Readings": [["Probe", "Temperature", "Reading"], ["A", 21, 7], ["B", 24, 9]],
            "Staff": [["Person", "Hours"], ["Nora", 38], ["Owen", 40]],
            "Shifts": [["Person", "Day", "Length"], ["Nora", "Mon", 8], ["Nora", "Tue", 7], ["Owen", "Mon", 9]]},
}


@dataclass(frozen=True)
class Case:
    workbook: str
    view: str             # the tab open when the question is asked
    question: str
    expected: tuple       # as regress/messy_cases.py grades it
    family: str


class _Tab:
    """One tab's rows, and what a key is computed with. ``kept``: the rows whose text column begins with a word."""

    def __init__(self, workbook: str, tab: str):
        head, *data = WORKBOOKS[workbook][tab]
        self.rows = [dict(zip(head, row)) for row in data]

    def kept(self, column=None, begins=""):
        return [row for row in self.rows if column is None or str(row[column]).startswith(begins)]

    def total(self, column, *where):
        return "scalar", sum(row[column] for row in self.kept(*where))

    def mean(self, column, *where):
        kept = self.kept(*where)
        return "scalar", sum(row[column] for row in kept) / len(kept)

    def high(self, column, *where):
        return "scalar", max(row[column] for row in self.kept(*where))

    def count(self, *where):
        return "scalar", len(self.kept(*where))

    def groups(self, key, column=None, mean=False):
        lines: dict = {}
        for row in self.rows:
            lines.setdefault(row[key], []).append(row[column] if column else 1)
        return "groups", {name: sum(held) / (len(held) if mean else 1) for name, held in lines.items()}

    def most(self, key, column, least=False):
        """The name whose rows add up to the most."""
        added = self.groups(key, column)[1]
        best = (min if least else max)(added.values())
        return "first", [name for name, figure in added.items() if figure == best]


def cases() -> list[Case]:
    out = []

    def ask(family, workbook, view, question, expected):
        assert view in WORKBOOKS[workbook], (workbook, view)
        out.append(Case(workbook, view, question, expected, family))

    def of(workbook):
        return {name: _Tab(workbook, name) for name in WORKBOOKS[workbook]}

    b = of("orders")
    ask("other", "orders", "Q1/Q2", "What is the total revenue?", b["Orders (EU)"].total("Revenue"))
    ask("other", "orders", "Q1/Q2", "total revenue by region", b["Orders (EU)"].groups("Region", "Revenue"))
    ask("other", "orders", "Q1/Q2", "Which region has the highest revenue?", b["Orders (EU)"].most("Region", "Revenue"))
    ask("other", "orders", "Orders (EU)", "What is the total amount?", b["Q1/Q2"].total("Amount"))
    ask("named", "orders", "Q1/Q2", "What is the total revenue on Orders (EU)?", b["Orders (EU)"].total("Revenue"))
    ask("named", "orders", "Orders (EU)", "What is the total on Q1/Q2?", b["Q1/Q2"].total("Amount"))
    ask("own", "orders", "Orders (EU)", "What is the total revenue?", b["Orders (EU)"].total("Revenue"))
    ask("own", "orders", "Q1/Q2", "What is the total amount?", b["Q1/Q2"].total("Amount"))
    ask("own", "orders", "Q1/Q2", "which item is the cheapest?", b["Q1/Q2"].most("Item", "Amount", least=True))
    b = of("shop")
    ask("other", "shop", "Expenses", "What is the total revenue?", b["Sales"].total("Revenue"))
    ask("other", "shop", "Staff", "What was the total revenue in January 2026?", b["Sales"].total("Revenue", "Date", "2026-01"))
    ask("other", "shop", "Staff", "how many units did we sell?", b["Sales"].total("Units"))
    ask("other", "shop", "Expenses", "average salary", b["Staff"].mean("Salary"))
    ask("other", "shop", "Sales", "who has the highest salary?", b["Staff"].most("Name", "Salary"))
    ask("other", "shop", "Sales", "total amount by category", b["Expenses"].groups("Category", "Amount"))
    ask("other", "shop", "Sales", "How much did we spend on rent?", b["Expenses"].total("Amount", "Category", "Rent"))
    ask("other", "shop", "Expenses", "how much did we make from coats?", b["Sales"].total("Revenue", "Product", "Coat"))
    ask("named", "shop", "Sales", "What is the total of the expenses?", b["Expenses"].total("Amount"))
    ask("named", "shop", "Expenses", "What are our total sales?", b["Sales"].total("Revenue"))
    ask("own", "shop", "Expenses", "What is the total amount?", b["Expenses"].total("Amount"))
    ask("own", "shop", "Expenses", "how much was it in total for January?", b["Expenses"].total("Amount", "Date", "2026-01"))
    ask("own", "shop", "Sales", "what is the total for February?", b["Sales"].total("Revenue", "Date", "2026-02"))
    ask("own", "shop", "Staff", "how many clerks do we have?", b["Staff"].count("Role", "Clerk"))
    b = of("people")
    ask("other", "people", "Leave", "What is the average annual salary?", b["Employees"].mean("Annual Salary"))
    ask("other", "people", "Budget", "total days off taken", b["Leave"].total("Days"))
    ask("other", "people", "Employees", "Which department has the largest budget?", b["Budget"].most("Department", "Budget"))
    ask("other", "people", "Employees", "how many sick days were taken?", b["Leave"].total("Days", "Type", "Sick"))
    ask("named", "people", "Employees", "how many rows are in the Leave sheet?", b["Leave"].count())
    ask("own", "people", "Leave", "who took the most days?", b["Leave"].most("Employee", "Days"))
    ask("own", "people", "Employees", "how many people work in finance?", b["Employees"].count("Department", "Finance"))
    b = of("months")
    ask("alike", "months", "February", "What is the total?", b["February"].total("Total"))
    ask("alike", "months", "March", "who has the highest total?", b["March"].most("Customer", "Total"))
    ask("alike", "months", "January", "total for Pine", b["January"].total("Total", "Customer", "Pine"))
    ask("named", "months", "March", "What is the total for January?", b["January"].total("Total"))
    ask("named", "months", "January", "who had the highest total in February?", b["February"].most("Customer", "Total"))
    ask("named", "months", "February", "total for Oak in March", b["March"].total("Total", "Customer", "Oak"))
    b = of("stock")
    ask("other", "stock", "Inventory", "What is the total cost?", b["Purchases"].total("Cost"))
    ask("other", "stock", "Purchases", "total quantity in Leeds", b["Inventory"].total("Quantity", "Warehouse", "Leeds"))
    ask("other", "stock", "Purchases", "What is the total refund?", b["Returns"].total("Refund"))
    ask("other", "stock", "Returns", "which supplier did we pay the most?", b["Purchases"].most("Supplier", "Cost"))
    ask("other", "stock", "Purchases", "how many were returned broken?", b["Returns"].count("Reason", "Broken"))
    ask("own", "stock", "Returns", "how much did we refund for A1?", b["Returns"].total("Refund", "SKU", "A1"))
    ask("own", "stock", "Purchases", "how much did we spend with Acme?", b["Purchases"].total("Cost", "Supplier", "Acme"))
    b = of("school")
    ask("other", "school", "Fees", "What is the average score?", b["Grades"].mean("Score"))
    ask("other", "school", "Grades", "who has the most absences?", b["Attendance"].most("Student", "Absences"))
    ask("other", "school", "Attendance", "total balance", b["Fees"].total("Balance"))
    ask("other", "school", "Fees", "what is the highest score in math?", b["Grades"].high("Score", "Subject", "Math"))
    ask("named", "school", "Grades", "how much was paid in fees in total?", b["Fees"].total("Paid"))
    ask("own", "school", "Fees", "who still owes the most?", b["Fees"].most("Student", "Balance"))
    ask("own", "school", "Attendance", "how many students were never absent?", ("scalar", sum(row["Absences"] == 0 for row in b["Attendance"].rows)))
    b = of("travel")
    ask("other", "travel", "Hotels", "What is the total fare?", b["Flights"].total("Fare"))
    ask("other", "travel", "Flights", "total nights", b["Hotels"].total("Nights"))
    ask("other", "travel", "Flights", "total price", b["Hotels"].total("Price"))
    ask("named", "travel", "Hotels", "what is the most expensive flight?", b["Flights"].most("Trip", "Fare"))
    ask("own", "travel", "Hotels", "how much is Rome?", b["Hotels"].total("Price", "Trip", "Rome"))
    ask("own", "travel", "Flights", "how much is Rome?", b["Flights"].total("Fare", "Trip", "Rome"))
    b = of("rent")
    ask("other", "rent", "Leases", "What is the total cost?", b["Repairs"].total("Cost"))
    ask("other", "rent", "Repairs", "total rent", b["Leases"].total("Rent"))
    ask("other", "rent", "Repairs", "What is the total charge?", b["Bills"].total("Charge"))
    ask("other", "rent", "Bills", "What is the average cost?", b["Repairs"].mean("Cost"))
    ask("other", "rent", "Bills", "highest rent", b["Leases"].high("Rent"))
    ask("other", "rent", "Leases", "total charge by month", b["Bills"].groups("Month", "Charge"))
    ask("word", "rent", "Repairs", "what is the total cost for unit 1A?", b["Repairs"].total("Cost", "Unit", "1A"))
    ask("own", "rent", "Bills", "how much did we pay for water?", b["Bills"].total("Charge", "Utility", "Water"))
    ask("own", "rent", "Leases", "who pays the most?", b["Leases"].most("Tenant", "Rent"))
    ask("named", "rent", "Leases", "how much did repairs cost us?", b["Repairs"].total("Cost"))
    b = of("pay")
    ask("other", "pay", "Payroll", "What is the average salary?", b["Contracts"].mean("Salary"))
    ask("other", "pay", "Contracts", "total wages", b["Payroll"].total("Wages"))
    ask("other", "pay", "Contracts", "who got the biggest bonus?", b["Bonuses"].most("Worker", "Bonus"))
    ask("other", "pay", "Payroll", "total salary", b["Contracts"].total("Salary"))
    ask("other", "pay", "Bonuses", "What are the total wages for the red team?", b["Payroll"].total("Wages", "Team", "Red"))
    ask("other", "pay", "Contracts", "Which worker has the highest wages?", b["Payroll"].most("Worker", "Wages"))
    ask("alike", "pay", "Contracts", "how many workers are there?", b["Contracts"].count())
    ask("alike", "pay", "Bonuses", "how many workers are there?", b["Bonuses"].count())
    ask("own", "pay", "Payroll", "who earns the least?", b["Payroll"].most("Worker", "Wages", least=True))
    ask("named", "pay", "Payroll", "total bonuses paid", b["Bonuses"].total("Bonus"))
    b = of("trade")
    ask("other", "trade", "Exports", "What is the total turnover?", b["Orders"].total("Turnover"))
    ask("other", "trade", "Orders", "What is the total billed?", b["Invoices"].total("Billed"))
    ask("other", "trade", "Orders", "What is the total value?", b["Exports"].total("Value"))
    ask("other", "trade", "Invoices", "total turnover for Mill", b["Orders"].total("Turnover", "Client", "Mill"))
    ask("other", "trade", "Exports", "how much was billed in total?", b["Invoices"].total("Billed"))
    ask("other", "trade", "Invoices", "Which client has the highest turnover?", b["Orders"].most("Client", "Turnover"))
    ask("own", "trade", "Exports", "What is the total value?", b["Exports"].total("Value"))
    ask("own", "trade", "Orders", "how much did Mill spend?", b["Orders"].total("Turnover", "Client", "Mill"))
    ask("alike", "trade", "Invoices", "who is the biggest client?", b["Invoices"].most("Client", "Billed"))
    ask("alike", "trade", "Orders", "who is the biggest client?", b["Orders"].most("Client", "Turnover"))
    ask("named", "trade", "Orders", "total of the invoices", b["Invoices"].total("Billed"))
    b = of("clinic")
    ask("other", "clinic", "Visits", "What is the total duration?", b["Surgeries"].total("Duration"))
    ask("other", "clinic", "Surgeries", "how many minutes in total?", b["Visits"].total("Minutes"))
    ask("other", "clinic", "Surgeries", "average minutes per doctor", b["Visits"].groups("Doctor", "Minutes", mean=True))
    ask("other", "clinic", "Visits", "longest duration", b["Surgeries"].high("Duration"))
    ask("own", "clinic", "Beds", "how many beds are free in total?", ("scalar", b["Beds"].total("Beds")[1] - b["Beds"].total("Occupied")[1]))
    ask("own", "clinic", "Surgeries", "who did the longest operation?", b["Surgeries"].most("Surgeon", "Duration"))
    ask("named", "clinic", "Visits", "average length of a surgery", b["Surgeries"].mean("Duration"))
    b = of("fleet")
    ask("other", "fleet", "Vans", "What is the total distance?", b["Trips"].total("Distance"))
    ask("other", "fleet", "Trips", "What is the average mileage?", b["Vans"].mean("Mileage"))
    ask("other", "fleet", "Trips", "which van has the highest mileage?", b["Vans"].most("Van", "Mileage"))
    ask("other", "fleet", "Vans", "total distance by driver", b["Trips"].groups("Driver", "Distance"))
    ask("word", "fleet", "Trips", "What is the total?", b["Trips"].total("Distance"))
    ask("word", "fleet", "Vans", "What is the total mileage?", b["Vans"].total("Mileage"))
    ask("word", "fleet", "Trips", "total distance for V1", b["Trips"].total("Distance", "Van", "V1"))
    ask("alike", "fleet", "Fuel", "which van used the most?", b["Fuel"].most("Van", "Litres"))
    ask("own", "fleet", "Fuel", "how much did we spend in total?", b["Fuel"].total("Total"))
    ask("named", "fleet", "Trips", "how much did we spend on fuel?", b["Fuel"].total("Total"))
    b = of("books")
    ask("word", "books", "Library", "how many titles are by Ito?", b["Library"].count("Author", "Ito"))
    ask("own", "books", "Members", "how many members are active?", b["Members"].count("Status", "Active"))
    ask("alike", "books", "Loans", "how many have the status Out?", b["Loans"].count("Status", "Out"))
    ask("alike", "books", "Members", "list the statuses with how many have each", b["Members"].groups("Status"))
    ask("alike", "books", "Loans", "count by status", b["Loans"].groups("Status"))
    ask("named", "books", "Library", "how many members do we have?", b["Members"].count())
    b = of("cafe")
    ask("word", "cafe", "Orders", "What is the total?", b["Orders"].total("Price"))
    ask("word", "cafe", "Orders", "what's the average?", b["Orders"].mean("Price"))
    ask("word", "cafe", "Tips", "what is the total?", b["Tips"].total("Tip"))
    ask("word", "cafe", "Tips", "give me the count", b["Tips"].count())
    ask("word", "cafe", "Orders", "average price", b["Orders"].mean("Price"))
    ask("word", "cafe", "Tips", "total tips", b["Tips"].total("Tip"))
    b = of("gym")
    ask("word", "gym", "Members", "what is the highest?", b["Members"].high("Fee"))
    ask("word", "gym", "Members", "what is the total number of members?", b["Members"].count())
    ask("word", "gym", "Members", "name the member with the highest fee", b["Members"].most("Member", "Fee"))
    ask("own", "gym", "Lockers", "what is the total?", b["Lockers"].total("Deposit"))
    b = of("target")
    ask("word", "target", "Sales", "What are the total sales?", b["Sales"].total("Revenue"))
    ask("word", "target", "Sales", "who has the highest sales?", b["Sales"].most("Rep", "Revenue"))
    ask("other", "target", "Visits", "total bonus", b["Targets"].total("Bonus"))
    ask("other", "target", "Visits", "total revenue", b["Sales"].total("Revenue"))
    b = of("farm")
    ask("word", "farm", "Harvest", "total weight of the harvest", b["Harvest"].total("Tonnes"))
    ask("other", "farm", "Harvest", "what is the total labour?", b["Costs"].total("Labour"))
    ask("other", "farm", "Costs", "how many tonnes in total?", b["Harvest"].total("Tonnes"))
    ask("other", "farm", "Harvest", "total seed cost", b["Costs"].total("Seed"))
    b = of("lab")
    ask("other", "lab", "Tests", "What is the highest reading?", b["Readings"].high("Reading"))
    ask("other", "lab", "Readings", "average result", b["Tests"].mean("Result"))
    ask("other", "lab", "Shifts", "total hours", b["Staff"].total("Hours"))
    ask("other", "lab", "Staff", "What is the total length?", b["Shifts"].total("Length"))
    ask("own", "lab", "Tests", "which sample has the highest result?", b["Tests"].most("Sample", "Result"))
    ask("other", "lab", "Staff", "average length per person", b["Shifts"].groups("Person", "Length", mean=True))
    return out
