"""The named coordinates of a program: every closed list the language, the decoder and the verifier read.

A form, an aggregate, a direction, a comparison, an answer type, a word role, a condition kind or a slot is one of these strings and nothing else. The later reader fills exactly these names, so a name added here
is a coordinate added to the engine. A score reaches the decoder only through a coordinate (see coordinate()), and a contribution names one.
"""
from __future__ import annotations

# The four forms.
SHOW = "show"          # a labelled cell, or a list of the values on the kept lines
AGG = "agg"            # sum, average, lowest, highest, count or distinct count over the kept lines
RANK = "rank"          # the top line, group or peer column
CALC = "calc"          # the difference, sum or ratio of two programs that each give one number
FORMS = (SHOW, AGG, RANK, CALC)
# Two forms the small reader has no head for (its closed form head is FORMS): CLEF's reading and the decoder name them.
CHECK = "check"        # a yes or no: whether any, no or every kept line meets a condition, or how one number compares
BREAKDOWN = "breakdown"  # a figure (sum, average, lowest, highest or count) for each group of a key column: one row each
PROGRAM_FORMS = (*FORMS, CHECK, BREAKDOWN)

# What an aggregate does.
SUM = "sum"
AVG = "avg"
MIN = "min"
MAX = "max"
COUNT = "count"
COUNT_DISTINCT = "countd"
AGGREGATES = (SUM, AVG, MIN, MAX, COUNT, COUNT_DISTINCT)
NUMBER_AGGREGATES = (SUM, AVG, MIN, MAX)
CELL_AGGREGATES = (AVG, MIN, MAX)     # figures of peer columns that differ cell by cell from line by line (Agg.cells); a total is the same either way
# The most lines in a row, as the sheet lists them, that the conditions keep ("how many consecutive wins"): a count no
# reading's aggregate slot names (it is not in AGGREGATES); only the order call's run question offers it (RUN below).
LONGEST_RUN = "run"
# A measure's median (its middle value, the mean of the two middle ones of an even count) and its standard deviation
# (the sample's, a spreadsheet's STDEV): figures of the whole series that no reading's aggregate slot names (they are
# not in AGGREGATES, whose list the reading call offers); only the order call's figure question offers them.
MEDIAN = "median"
DEVIATION = "stdev"
SERIES_AGGREGATES = (MEDIAN, DEVIATION)
# A measure's percentile (the number a stated percent of the way up its numbers in their order, between two of them
# the share of the step a spreadsheet's PERCENTILE takes) and two measures' correlation (Pearson's over the lines
# holding both numbers, a spreadsheet's CORREL): figures no reading's aggregate slot names (they are in neither
# AGGREGATES nor SERIES_AGGREGATES). Only the kinds call reads them (SLOT_PERCENTILE, SLOT_RELATION below), and a
# program of either fills that coordinate where another aggregate fills its aggregate's.
PERCENTILE = "percentile"
CORRELATION = "correl"
PERCENTILE_LEVELS = (1, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 99)     # the percents the kinds call offers
# The number of a table's own columns ("how many columns does the sheet have"): a count of no line and no measure, a
# fact of the sheet itself. No reading's aggregate slot names it; only the kinds call reads it (SLOT_SHEET below).
COLUMN_COUNT = "columns"

# Which way a rank runs.
HIGHEST = "highest"
LOWEST = "lowest"
DIRECTIONS = (HIGHEST, LOWEST)

# Whether a figure is read with its sign or by size.
SIGNED = "signed"
BY_SIZE = "by_size"        # a group or a peer column ranks by the size of its total
EACH_BY_SIZE = "each"      # a measure line by line, its sign dropped
STATED_BY_SIZE = "stated"  # the signed result, stated by its size
SIZES = (SIGNED, BY_SIZE, EACH_BY_SIZE, STATED_BY_SIZE)

# What a rank ranks.
ENTITY_LINE = "line"       # the line holding the top value
ENTITY_GROUP = "group"     # the key whose lines add up highest
ENTITY_PEER = "peer"       # the peer column holding the top value across the kept lines
RANK_ENTITIES = (ENTITY_LINE, ENTITY_GROUP, ENTITY_PEER)

# How a number compares.
GE = ">="
GT = ">"
LE = "<="
LT = "<"
NE = "!="
COMPARISONS = (GE, GT, LE, LT, NE)
EQ = "="
CHECK_OPS = (GE, GT, LE, LT, EQ, NE)
# What a number condition may do: the small reader's closed head reads COMPARISONS; equality ("with zero calories",
# "exactly 3 wins") is the plain reading of a stated number no comparison word qualifies.
COMPARE_OPS = (EQ, *COMPARISONS)
# A number between two numbers the question states, both ends kept (language.Between): no comparison the reading call
# offers (it is not in COMPARISONS); only the order call's range question reads it, as comparison:between.
BETWEEN = "between"

# What a check asks of the kept lines.
ANY = "any"            # some kept line exists
NO = "no"              # no kept line exists
EVERY = "every"        # every line the base conditions keep also meets one more condition
EVERY_COLUMN = "every"  # listing:every, a listing of every one of a table's own columns: what a question naming no column lists
VERSUS = "versus"      # one number against a stated number or another program's number
IS = "is"              # the top line's shown value, or the top group's key, against a stated text or number
SAME = "same"          # the top line (or group) by one rank is also the top one by another
QUANTIFIERS = (ANY, NO, EVERY, VERSUS, IS, SAME)
# The two outcomes of a versus a question names in its own words ("more or less than 2126", "before or after the 3S"):
# the word for the left number above the right one, and the word for it below. The words are the reading's, never ours.
SAID_ABOVE = "above"
SAID_BELOW = "below"
SAID_SIDES = (SAID_ABOVE, SAID_BELOW)

# Which line a read takes beside the one its conditions keep ("who finished after Bo?"): a slot the small reader has
# no head for; CLEF's reading names it.
AFTER = "after"        # the first data line below the first kept line
BEFORE = "before"      # the last data line above it
NEIGHBOURS = (AFTER, BEFORE)
# Which end of a table a question takes its lines from by where they stand ("the first venue", "the last 3 entries"):
# a slot only its own closed question fills (engine/program/closed.py order_record), never the stock reading.
FIRST = "first"        # the lines at the top of the table, as the sheet lists them
LAST = "last"          # the lines at its bottom
ORDER_ENDS = (FIRST, LAST)
RUN = "run"            # order:run, lines in an unbroken row as the sheet lists them: the same call's run question

# Arithmetic on one line, and between two programs.
PLUS = "+"
MINUS = "-"
TIMES = "*"
OVER = "/"
ROW_OPS = (PLUS, MINUS, TIMES, OVER)
PERCENT_OP = "%"   # a rate's percent of a measure (PercentOf): a row operator apart from ROW_OPS, so the trained readers' operator
                   # classes stay ROW_OPS and only a reading that scores it offers a percent
GRAIN_MONTH = "year_month"     # a date key grouped by its year-month (sql_ast.DatePart's part of that name)
GRAIN_YEAR = "year"            # a date key grouped by its year
GRAIN_CALENDAR_MONTH = "month"     # a date key grouped by its month of any year, every October together (DatePart "month")
GRAIN_WEEKDAY = "weekday"         # a date key grouped by its day of the week, every Monday together (DatePart "weekday": ISO, Monday 1 to Sunday 7)
GRAINS = (GRAIN_MONTH, GRAIN_YEAR, GRAIN_CALENDAR_MONTH, GRAIN_WEEKDAY)
BREAKDOWN_GRAINS = (GRAIN_MONTH, GRAIN_YEAR)     # a breakdown's: "orders per month" runs month by month
GRAIN_HOUR = "hour"     # a date key grouped by the hour of the day its cells write, every 9 o'clock hour together (the stored hour, 0 to 23: store.hour_column)
GRAINS += (GRAIN_HOUR,)
CALC_OPS = (MINUS, PLUS, OVER)

# What the answer is. The fine list is what the question reads as (answer_location.txt); a program states a coarse type, since a sheet does not say whether a name is a person's or a company's.
A_NUMBER = "number"
A_COUNT = "count"
A_PERCENT = "percent"
A_DATE = "date"
A_PERSON = "person"
A_COMPANY = "company"
A_CODE = "code"
A_LIST = "list"
A_NAME = "name"
A_PLACE = "place"
A_MONEY = "money"
A_QUANTITY = "quantity"
A_YES_NO = "yes_no"
ANSWER_TYPES = (A_NUMBER, A_COUNT, A_PERCENT, A_DATE, A_PERSON, A_COMPANY, A_CODE, A_LIST, A_PLACE, A_MONEY, A_QUANTITY)
PROGRAM_ANSWER_TYPES = (A_NUMBER, A_COUNT, A_PERCENT, A_DATE, A_NAME, A_LIST, A_YES_NO)
NAME_TYPES = (A_PERSON, A_COMPANY, A_CODE, A_PLACE)
FIGURE_TYPES = (A_MONEY, A_QUANTITY)

# What a word of the question does.
ROLE_MEASURE = "measure"
ROLE_KEY = "key"
ROLE_FILTER = "filter"
ROLE_CONTEXT = "context"
WORD_ROLES = (ROLE_MEASURE, ROLE_KEY, ROLE_FILTER, ROLE_CONTEXT)

# The conditions.
C_EQUALS = "equals"
C_CONTAINS = "contains"
C_PERIOD = "period"
C_COMPARISON = "comparison"
C_BLANK = "blank"
C_SECTION = "section"
C_LINE = "line"
C_NOT_EQUALS = "not_equals"
CONDITION_KINDS = (C_EQUALS, C_CONTAINS, C_PERIOD, C_COMPARISON, C_BLANK, C_SECTION, C_LINE, C_NOT_EQUALS)

# Where a contained text must sit in its cell.
ANYWHERE = "anywhere"
STARTS = "starts"
ENDS = "ends"
ANCHORS = (ANYWHERE, STARTS, ENDS)

# What a measure is.
M_COLUMN = "column"
M_ROW_ARITHMETIC = "row_arithmetic"
M_SIZE = "size"
M_DATE = "date"
M_ACROSS = "across"
MEASURE_KINDS = (M_COLUMN, M_ROW_ARITHMETIC, M_SIZE, M_DATE, M_ACROSS)

# The slots a program's coordinates fill. Each has one weight in the additive formula.
SLOT_FORM = "form"
SLOT_AGGREGATE = "aggregate"
SLOT_DIRECTION = "direction"
SLOT_SIZE = "size"
SLOT_ENTITY = "entity"
SLOT_COMPARISON = "comparison"
SLOT_ROW_OP = "row_op"
SLOT_CALC_OP = "calc_op"
SLOT_CALC_LEFT = "calc_left"
SLOT_ANSWER_TYPE = "answer_type"
SLOT_TABLE = "table"
SLOT_MEASURE = "measure"
SLOT_KEY = "key"
SLOT_SHOWN = "shown"
SLOT_FILTER = "filter"
SLOT_VALUE = "value"
SLOT_CONTAINS = "contains"
SLOT_LINE = "line"
SLOT_SECTION = "section"
SLOT_PERIOD = "period"
SLOT_NUMBER = "number"
SLOT_BLANK = "blank"
SLOT_PEERS = "peers"
SLOT_LISTING = "listing"
SLOT_CONDITIONS = "conditions"
SLOT_QUANTIFIER = "quantifier"
SLOT_NEIGHBOUR = "neighbour"
SLOT_SAID = "said"         # a versus answered in the question's own words: said:above=<word>, said:below=<word>
SLOT_ORDER = "order"       # lines taken by where they stand in their table: order:first, order:last, order:run
SLOT_PLACES = "places"     # a figure stated rounded to a number of decimal places: places:2
SLOT_UNIT = "unit"         # a figure stated in a unit of magnitude, by its power of ten: unit:12 is trillions
SLOT_NTH = "nth"           # the one line or group that stands at a place of a ranking below its top: nth:2 is the second
SLOT_NAMED = "named"       # how many cell values the question names together: named:many is three or more
SLOT_TIE = "tie"           # the order a question states for ties of a ranking: tie:up (A to Z, lowest first), tie:down
TIE_UP, TIE_DOWN = "up", "down"
TIES = (TIE_UP, TIE_DOWN)
MANY_NAMED = "many"
SLOT_BANDS = "bands"       # the ranges a question states for a number column's groups, by their edges: bands:0|18|30|50|+
SLOT_SETTLED = "settled"   # the day, month or year the side call settled the side of (closed.side_record), a time and no line: settled:2026-12-14
SLOT_BOUNDS = "bounds"     # how many of its stated numbers a question compares: bounds:each is two or more, each with its own figure
EACH_BOUND = "each"
# What the kinds call reads of the question alone (closed.kinds_record): each joins the reading only where the API
# holds it likelier than none, and the decoder builds its forms only where it is set.
SLOT_GROUPS = "groups"     # the groups of a key column kept by a figure of their own (language.Groups): groups:repeated, groups:single, groups:count, groups:sum, groups:avg
KEPT_REPEATED = "repeated"     # the groups of more than one line: the values that appear more than once
KEPT_SINGLE = "single"         # the groups of exactly one line: the values that appear once
KEPT_STATED = (COUNT, SUM, AVG)     # the groups whose count of lines, total or average compares with a number the question states
KEPT_OVERALL = "overall"       # the groups whose average of a measure compares with its average over every data line ("above the overall average")
KEPT = (KEPT_REPEATED, KEPT_SINGLE, *KEPT_STATED, KEPT_OVERALL)
SLOT_PLACE = "place"       # the place a named line or group holds in a ranking (Rank.place): place:held
PLACE_HELD = "held"
SLOT_GRAIN = "grain"       # the part of a date the question groups by, where no column holds it: grain:weekday
SLOT_EITHER = "either"     # two conditions either of which keeps a line (language.Either): either:or
EITHER_OR = "or"
SLOT_LENGTH = "length"     # a text measured by how long it is (language.Words, CompareLength): length:characters, length:words
LENGTH_CHARACTERS, LENGTH_WORDS = "characters", "words"
SLOT_OWN = "own"           # a column against a figure of its own (language.CompareOwn): own:avg, own:median, own:max, own:min
SLOT_PER = "per"           # one average over a key's groups of each group's own count or total (language.group_average): per:count, per:sum
SLOT_CHANGE = "change"     # a change stated as a share of where it started (language.change_sides): change:share
CHANGE_SHARE = "share"
SLOT_PAIRS = "pairs"       # the pairs two columns' values make together (Agg.also, Rank.also, a breakdown of two keys): pairs:counted, pairs:ranked, pairs:each
PAIRS_COUNTED, PAIRS_RANKED, PAIRS_EACH = "counted", "ranked", "each"
SLOT_EXTENT = "extent"     # what a date column's days cover: the days between its two ends (language.day_spread), its different years or months (Agg.grain): extent:days, extent:year, extent:year_month
EXTENT_DAYS = "days"
SLOT_PERCENTILE = "percentile"     # a number column's percentile, by its percent (Agg.level): percentile:90
SLOT_RELATION = "relation"     # how two number columns move together (Agg.also of a CORRELATION): relation:correlation
RELATION_CORRELATION = "correlation"
SLOT_TAKEN = "taken"       # one figure of the few highest or lowest numbers of its own measure (language.Taken by a direction): taken:highest, taken:lowest
SLOT_HOUR_FROM = "hour_from"         # the whole hour the kept part of the day starts at (language.InHours.start): hour_from:9
SLOT_HOUR_BEFORE = "hour_before"     # the whole hour the kept part of the day ends before (language.InHours.end): hour_before:17
HOURS_FROM = tuple(range(24))         # 0:00, the day's start, to 23:00
HOURS_BEFORE = tuple(range(1, 25))    # 1:00 to 24:00, the day's end
SLOT_BOTH = "both"         # two parts of one column's cells a line holds together, or the first without the second (language.Both): both:and, both:without
BOTH_AND, BOTH_WITHOUT = "and", "without"
SLOT_APART = "apart"       # the days between two date columns of one line (language.DaysBetween, CompareDays): apart:figure, apart:lines
APART_FIGURE = "figure"        # a figure of each line's days between: their average, highest, lowest or total
APART_LINES = "lines"          # the lines kept by their days between, held against a number the question states
# The slots only the kinds call fills (engine/program/closed.py KINDS): what it reads of a question's kind. They are
# the kinds list's evidence (engine/program/answer.py): the stock reading and the late reading hold none of them, and a
# program's coordinate of one is a term of its score only where the reading holds it (engine/program/scoring.py
# read_names).
KIND_SLOTS = frozenset({SLOT_GROUPS, SLOT_PLACE, SLOT_GRAIN, SLOT_EITHER, SLOT_LENGTH, SLOT_OWN, SLOT_PER, SLOT_CHANGE, SLOT_PAIRS, SLOT_EXTENT,
                        SLOT_PERCENTILE, SLOT_RELATION})
KIND_SLOTS = KIND_SLOTS | {SLOT_TAKEN}
# two number columns multiplied line by line (a RowArithmetic of two columns under TIMES: product:lines), and one
# column's average weighted by another (language.weighted_average: product:weighted)
SLOT_PRODUCT = "product"
PRODUCT_LINES, PRODUCT_WEIGHTED = "lines", "weighted"
KIND_SLOTS = KIND_SLOTS | {SLOT_PRODUCT}
KIND_SLOTS |= frozenset({SLOT_HOUR_FROM, SLOT_HOUR_BEFORE})

SLOTS = (SLOT_FORM, SLOT_AGGREGATE, SLOT_DIRECTION, SLOT_SIZE, SLOT_ENTITY, SLOT_COMPARISON, SLOT_ROW_OP, SLOT_CALC_OP, SLOT_CALC_LEFT, SLOT_ANSWER_TYPE, SLOT_TABLE, SLOT_MEASURE, SLOT_KEY, SLOT_SHOWN, SLOT_FILTER, SLOT_VALUE,
         SLOT_CONTAINS, SLOT_LINE, SLOT_SECTION, SLOT_PERIOD, SLOT_NUMBER, SLOT_BLANK, SLOT_PEERS, SLOT_LISTING, SLOT_CONDITIONS, SLOT_QUANTIFIER, SLOT_NEIGHBOUR, SLOT_SAID, SLOT_ORDER,
         SLOT_PLACES, SLOT_UNIT, SLOT_NTH, SLOT_NAMED, SLOT_TIE, SLOT_BANDS, SLOT_BOUNDS, SLOT_GROUPS, SLOT_PLACE, SLOT_GRAIN, SLOT_EITHER, SLOT_LENGTH, SLOT_OWN, SLOT_PER, SLOT_CHANGE,
         SLOT_PAIRS, SLOT_EXTENT, SLOT_PERCENTILE, SLOT_RELATION, SLOT_SETTLED)
SLOTS = (*SLOTS, SLOT_TAKEN)
SLOTS = (*SLOTS, SLOT_PRODUCT)
SLOTS += (SLOT_HOUR_FROM, SLOT_HOUR_BEFORE)
KIND_SLOTS = KIND_SLOTS | {SLOT_BOTH}
SLOTS = (*SLOTS, SLOT_BOTH)
# A bound that is a multiple of another figure, read by the kinds call (closed.MULTIPLE_QUESTION, DEVIATIONS_QUESTION).
SLOT_MULTIPLE = "multiple"     # a bound that is a plain multiple of a figure (CompareOwn.factor, CompareColumns.factor): multiple:2, multiple:0.5
MULTIPLES = (0.5, 1.5, 2, 3, 4, 5, 10)     # the plain multiples the kinds call offers: a half, one and a half, double, three, four, five and ten times
SLOT_DEVIATIONS = "deviations"     # a bound a number of sample standard deviations above or below a column's average (CompareOwn.deviations): deviations:2
DEVIATION_COUNTS = (1, 2, 3)     # the numbers of standard deviations the kinds call offers
KIND_SLOTS = KIND_SLOTS | {SLOT_MULTIPLE, SLOT_DEVIATIONS}
SLOTS = (*SLOTS, SLOT_MULTIPLE, SLOT_DEVIATIONS)
SLOT_WITHIN = "within"     # a number within a stated percent of its column's average, on either side (CompareOwn.within): within:share
WITHIN_SHARE = "share"     # the one value the kinds call reads of it (closed.WITHIN_QUESTION); the percent is a number the reading states
KIND_SLOTS = KIND_SLOTS | {SLOT_WITHIN}
SLOTS = (*SLOTS, SLOT_WITHIN)
KIND_SLOTS |= {SLOT_APART}
SLOTS += (SLOT_APART,)
# The highest group's figure against the lowest's, read by the kinds call (closed.GAP_QUESTION): their difference or
# how many times one is the other (language.group_gap)
SLOT_GAP = "gap"     # gap:difference, gap:ratio
GAP_DIFFERENCE, GAP_RATIO = "difference", "ratio"
GAP_OPS = {GAP_DIFFERENCE: MINUS, GAP_RATIO: OVER}     # each gap's calculation of the two figures
KIND_SLOTS |= {SLOT_GAP}
SLOTS += (SLOT_GAP,)
SLOT_TAKEN_BY = "taken_by"     # one figure of the few lines holding another column's highest or lowest values, a date column's latest or earliest (language.Taken.by): taken_by:highest, taken_by:lowest
KIND_SLOTS |= {SLOT_TAKEN_BY}
SLOTS += (SLOT_TAKEN_BY,)
# A question about the sheet itself, read by the kinds call (closed.SHEET_QUESTION): how many columns it has, or which
# of its columns holds the most blank cells over its data lines: sheet:columns, sheet:blanks
SLOT_SHEET = "sheet"
SHEET_COLUMNS = "columns"     # the number of the table's own columns (an Agg of COLUMN_COUNT)
SHEET_BLANKS = "blanks"       # which of its own columns holds the most blank cells (Rank.blanks)
KIND_SLOTS |= {SLOT_SHEET}
SLOTS += (SLOT_SHEET,)

# The fixed semantics, each named so a read-as line or a test can cite one.
SEM_SIGNS = "signs"
SEM_BLANKS = "blanks"
SEM_PRINTED = "printed_lines"
SEM_TIES = "ties"
SEM_PERIODS = "periods"
SEM_UNITS = "units"
SEM_PARTIAL = "partial_value"
SEM_FOLD = "case_and_spacing"
SEM_MIXED = "mixed_columns"
SEM_REPEATED = "repeated_rows"
SEMANTICS = (SEM_SIGNS, SEM_BLANKS, SEM_PRINTED, SEM_TIES, SEM_PERIODS, SEM_UNITS, SEM_PARTIAL, SEM_FOLD, SEM_MIXED, SEM_REPEATED)

# What a question's sign word says: how a figure stored with a sign is read.

# What a question's period words say.

# The verifier's evidence. Each result carries these by name; none of them decides alone until the chooser weighs them.
EV_RAN = "ran"
EV_FAILED = "failed"
EV_EMPTY = "empty"
EV_BARE_ZERO = "bare_zero"
EV_ROW_DUMP = "row_dump"
EV_MANY_ROWS = "many_rows_for_one_value"
EV_WRONG_KIND = "wrong_kind"
EV_ROW_COUNT_FOR_AMOUNT = "row_count_for_amount"
EV_FRACTION_FOR_COUNT = "fraction_for_count"
EV_TOO_LARGE_FOR_SHARE = "too_large_for_share"
EV_TYPE_AGREES = "type_agrees"
EV_SHAPE_AGREES = "shape_agrees"
EV_PRINTED_TIE = "printed_total_tie"
EV_FILTER_DID_NOTHING = "filter_did_nothing"
EV_REPEATED_LINES = "first_of_repeated_lines"
EV_ADDS_TWICE = "adds_twice"
EVIDENCE = (EV_RAN, EV_FAILED, EV_EMPTY, EV_BARE_ZERO, EV_ROW_DUMP, EV_MANY_ROWS, EV_WRONG_KIND, EV_ROW_COUNT_FOR_AMOUNT, EV_FRACTION_FOR_COUNT, EV_TOO_LARGE_FOR_SHARE, EV_TYPE_AGREES, EV_SHAPE_AGREES, EV_PRINTED_TIE,
            EV_FILTER_DID_NOTHING, EV_REPEATED_LINES, EV_ADDS_TWICE)


# Which word role fills which slot: the question reader's word heads read onto the program's slots through this.
ROLE_OF_SLOT = {SLOT_MEASURE: ROLE_MEASURE, SLOT_KEY: ROLE_KEY, SLOT_SHOWN: ROLE_KEY, SLOT_PEERS: ROLE_KEY, SLOT_FILTER: ROLE_FILTER, SLOT_VALUE: ROLE_FILTER, SLOT_CONTAINS: ROLE_FILTER, SLOT_LINE: ROLE_FILTER, SLOT_SECTION: ROLE_FILTER, SLOT_PERIOD: ROLE_FILTER, SLOT_NUMBER: ROLE_FILTER,
                SLOT_BLANK: ROLE_FILTER, SLOT_TABLE: ROLE_CONTEXT}


def coarse_type(fine: str) -> str:
    """The type a program can state for what a question reads as: a person or a place is a name, a sum of money a number."""
    return A_NAME if fine in NAME_TYPES else A_NUMBER if fine in FIGURE_TYPES else fine


def coordinate(slot: str, *parts: object) -> str:
    """A coordinate's name: its slot, then what fills it. coordinate(SLOT_AGGREGATE, SUM) is "aggregate:sum"; coordinate(SLOT_VALUE, "t0.3", "ees") is "value:t0.3=ees"."""
    if slot not in SLOTS:
        raise ValueError(f"unknown slot: {slot}")
    return f"{slot}:" + "=".join(str(part) for part in parts)


def slot_of(name: str) -> str:
    """The slot a coordinate's name fills."""
    return name.split(":", 1)[0]


def contains_parts(name: str) -> tuple[str, str, str] | None:
    """A contains coordinate's column, the text its cells hold and where the text sits (the one reading of the names
    coordinate(SLOT_CONTAINS, column, text[, anchor]) writes): "contains:t0.3=ees" is ("t0.3", "ees", ANYWHERE) and
    "contains:t0.3=ees=starts" is ("t0.3", "ees", STARTS). A text may hold "=": only a last part that is an anchor,
    after some text, is read as one. None for another slot's name."""
    if not name.startswith(f"{SLOT_CONTAINS}:"):
        return None
    column, _, rest = name.split(":", 1)[1].partition("=")
    head, _, tail = rest.rpartition("=")
    return (column, head, tail) if head and tail in ANCHORS else (column, rest, ANYWHERE)
