"""The named coordinates of a program: every closed list the language, the decoder and the verifier read.

A form, an aggregate, a direction, a comparison, an answer type, a word role, a condition kind or a slot is one of these strings and nothing else. The later reader fills exactly these names, so a name added here
is a coordinate added to the engine. A score reaches the decoder only through a coordinate (see coordinate()), and a contribution names one.
"""
from __future__ import annotations

from engine.sheet.names import ENDS, OPENS, STARTS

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
# One figure of a line over another, of the kept lines together: the total of the one over the total of the other ("the
# profit margin of each region" is all its profit over all its revenue, no total and no average of its lines' margins).
# Of a measure that is such a figure (language.one_over_another); no reading names it as an aggregate.
RATIO = "ratio"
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
# A figure of a breakdown or of a group rank worked out of two figures of the group's own lines (language.GroupCalc:
# "what percentage of orders were returned in each region", "which region has the highest return rate"). No reading's
# aggregate slot names it: the calculation and its two figures fill their own coordinates.
GROUP_CALC = "group calc"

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
ACROSS_OP = "across"   # peer columns added across (Across): a row operator apart from ROW_OPS, which no closed question reads; the
                       # formula question asks of two columns, and answers none for twelve months added (2026-12-24)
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
# The groups no column of a sheet lists (2026-12-25): each line's is worked out from the day or the number its key's cell
# holds, and stored beside it (store.group_column), so a program groups by it as by a column's own values. "Which quarter
# had the highest total amount" was answered with one day and its amount, "how many albums came out in each decade" with
# each year's count: of 25 questions made up for them, none right.
GRAIN_QUARTER = "quarter"      # three months of a year: "2023-Q1"
GRAIN_HALF = "half_year"       # six months of a year: "2023-H1"
GRAIN_WEEK = "week"            # seven days from a Monday, by that Monday's day: "2023-04-17"
GRAIN_WEEKEND = "weekend"      # Monday to Friday against Saturday and Sunday: "Weekday", "Weekend"
GRAIN_YEARS = "years"          # runs of a date's years, or of a column of years, all equally long: years:10 is "1990-1999"
GRAIN_WIDTH = "width"          # ranges of a number, all equally wide: width:10 is "20-29"
GRAIN_RANGES = "ranges"        # the ranges of a number a question writes out (semantics.bands_name), on the column's own scale (own_ranges): ranges:0..18|18..30|30..50|50..
DAY_GROUPS = (GRAIN_QUARTER, GRAIN_HALF, GRAIN_WEEK, GRAIN_WEEKEND)     # worked out from a day alone
GROUP_GRAINS = (*DAY_GROUPS, GRAIN_YEARS, GRAIN_WIDTH, GRAIN_RANGES)
DAY_PARTS = (GRAIN_YEARS, GRAIN_YEAR, GRAIN_HALF, GRAIN_QUARTER, GRAIN_MONTH, GRAIN_CALENDAR_MONTH, GRAIN_WEEK, GRAIN_WEEKEND, GRAIN_WEEKDAY, GRAIN_HOUR)     # the parts of one date, the longest first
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

# Where a contained text must sit in its cell: anywhere in it, or where a mark of a sheet's cells stands (engine/sheet/names.py).
ANYWHERE = "anywhere"
# The text is one item of the cells that write several, set apart by a mark: a comma, a semicolon, an upright, a slash, an
# ampersand, a hyphen, or the quotes of a list written in brackets ("['Python', 'R']"). The mark is the column's own
# (semantics.item_mark); a "(" after it: where a bracket may follow an item and is none of its name ("Lee (2), Day").
ITEMS = {f"item{mark}": mark for mark in (*(each + bracket for bracket in ("", "(") for each in (",", ";", "|", "/", "&", "-")), "'")}
ANCHORS = (ANYWHERE, STARTS, OPENS, ENDS, *ITEMS)
# where a stated text stands in a cell as words of its own, never inside a longer word (semantics.spaced): anywhere, first or
# last ("titles with the word love", "titles that start with the word the", "players with the surname Smith")
WORDS_AT = {"word": ANYWHERE, "first word": STARTS, "last word": ENDS}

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
SLOT_NAMED = "named"       # how many cell values the question names together: named:many is three or more, named:<n> a list of n, more than six
SLOT_TIE = "tie"           # the order a question states for ties of a ranking: tie:up (A to Z, lowest first), tie:down
TIE_UP, TIE_DOWN = "up", "down"
TIES = (TIE_UP, TIE_DOWN)
MANY_NAMED = "many"
SLOT_BANDS = "bands"       # the ranges a question states for a number column's groups (semantics.bands_name): bands:0..18|18..30|30..50|50..
SLOT_SETTLED = "settled"   # the day, month or year the side call settled the side of (closed.side_record), a time and no line: settled:2026-12-14
SLOT_BOUNDS = "bounds"     # how many of its stated numbers a question compares: bounds:each is two or more, each with its own figure
EACH_BOUND = "each"
BELOW_ZERO = "below"       # bounds:below: an amount the question states is how far below zero the figure lies ("a deficit over $60 billion")
# What the kinds call reads of the question alone (closed.kinds_record): each joins the reading only where the API
# holds it likelier than none, and the decoder builds its forms only where it is set.
SLOT_GROUPS = "groups"     # the groups of a key column kept by a figure of their own (language.Groups): groups:repeated, groups:single, groups:count, groups:sum, groups:avg
KEPT_REPEATED = "repeated"     # the groups of more than one line: the values that appear more than once
KEPT_SINGLE = "single"         # the groups of exactly one line: the values that appear once
KEPT_STATED = (COUNT, SUM, AVG)     # the groups whose count of lines, total or average compares with a number the question states
KEPT_OVERALL = "overall"       # the groups whose average of a measure compares with its average over every data line ("above the overall average")
KEPT_AVERAGE = "average"       # the groups whose total of a measure, or count of lines, compares with the average of all the groups' ("than the average vendor")
KEPT_OWN = (KEPT_OVERALL, KEPT_AVERAGE)     # the groups kept against an average, the question stating no number
KEPT_STANDS = "stands"         # the groups that stand with each different value of another column, or with each of those the question names
KEPT = (KEPT_REPEATED, KEPT_SINGLE, *KEPT_STATED, *KEPT_OWN, KEPT_STANDS)
KEPT_BY_MEASURE = (SUM, AVG, KEPT_OVERALL)     # those kept by a figure of another column, not by their lines
SLOT_STANDS = "stands"         # what the things asked for stand with (closed.STANDS_QUESTION): stands:every, every value another column holds, stands:named, each of those the question names
STANDS_EVERY, STANDS_NAMED = "every", "named"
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
APART_RANKED = "ranked"        # the line or the group whose days between are the most or the fewest, or each group's own
APART_ROWS = "rows"            # the days from one line's date to another line's (language.rows_apart)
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
# The times a question speaks of, read by the clock call (closed.clock_record) of a workbook whose times are hours and
# The part of its day an answer that is a day is asked as (day_part:year, language.Show.parts, Rank.parts), read by the
# asked-part call (closed.asked_part_record): "what year was it released" of a cell that writes 1998-08-06.
SLOT_DAY_PART = "day_part"
DAY_SAID = (GRAIN_YEAR, GRAIN_MONTH, GRAIN_CALENDAR_MONTH, GRAIN_QUARTER, GRAIN_WEEK, GRAIN_WEEKDAY)
KIND_SLOTS |= {SLOT_DAY_PART}
SLOTS += (SLOT_DAY_PART,)
# minutes: the unit a length of time is asked in (time_unit:minutes, language.Stated.time), and what a number the question
# states says there (timed:<number>=<what>), which no program fills: "90" is 1.5 hours, "after 5" 17:00.
SLOT_TIME_UNIT = "time_unit"
TIME_UNITS = {"hours": 3600, "minutes": 60, "seconds": 1, "days": 86400}     # each unit's seconds
DAY_UNITS = {"weeks": (1, 7), "months": (16, 487), "years": (4, 1461)}     # what a number of days is multiplied by and divided by to be one of the unit's, a month being 30.4375 days and a year 365.25 (sql_ast.DAYS_PER_UNIT)
SLOT_TIMED = "timed"
SLOT_SIZED = "sized"       # a stated number at one of its sizes: sized:<the size>=<the number the question writes>
TIMED_AM, TIMED_PM, TIMED_NONE = "am", "pm", "none"     # beside the units: a time of day before noon, one from noon on, and no time
SLOTS += (SLOT_TIME_UNIT, SLOT_TIMED, SLOT_SIZED)
# A share the question states as a bound, in percent ("more than half": stated_share:50), read by the lines call
# (closed.lines_record). No program fills it: it says which of the numbers the reading holds is a share, which the decoder
# holds against a column in that column's own scale (TableIndex.share_scale).
SLOT_STATED_SHARE = "stated_share"
SLOTS += (SLOT_STATED_SHARE,)
# The two figures one cell sets side by side are the same, or are not ("finished as a draw", "had a winner", of results
# 1-1 and 2-1), read by the figures call (closed.figures_scores): pair:same, pair:differ (language.CompareColumns under =
# and !=). Two columns' cells: SLOT_CELLS
SLOT_PAIR = "pair"
PAIR_SAME, PAIR_DIFFER = "same", "differ"
PAIR_BY_DAY = "by_day"        # two days with a time beside them held by the day alone
# A thing taken by the first or the last of the days its own lines hold, read by the clock call (closed.OWN_DAY): the
# customers who are new, or have not ordered since a day
SLOT_OWN_DAY, OWN_FIRST, OWN_LAST = "own_day", "first", "last"
OWN_DAYS = {OWN_FIRST: MIN, OWN_LAST: MAX}
KIND_SLOTS |= {SLOT_OWN_DAY}
SLOTS += (SLOT_OWN_DAY,)
PAIR_OPS = {EQ: PAIR_SAME, NE: PAIR_DIFFER}
KIND_SLOTS |= {SLOT_PAIR}
SLOTS += (SLOT_PAIR,)
# The table the things a question turns on have no line in, read by the absence call (closed.ABSENCE_QUESTION):
# absent:<table> (language.Absent)
SLOT_ABSENT = "absent"
KIND_SLOTS |= {SLOT_ABSENT}
SLOTS += (SLOT_ABSENT,)
# Whether a question asks for the whole of a column that holds one total of all its other values, read by the whole call
# (closed.WHOLE_QUESTION): whole:t0.2. No program fills it: it says which programs are read on the total's lines
# (decoder._of_the_whole).
SLOT_WHOLE = "whole"
SLOTS += (SLOT_WHOLE,)
# Whether a question asks of the things a column names alone, and not of its line for what is left over beside them ("all
# other institutions"), read by the leftover call (closed.LEFTOVER_QUESTION): leftover:t0.2=all other institutions. No
# program fills it: it says which programs are read without that line (decoder._less_leftover).
SLOT_LEFTOVER = "leftover"
SLOTS += (SLOT_LEFTOVER,)
# Every one of the things a question asks of, put in order ("rank the players by touchdowns", "products from cheapest to
# most expensive"), and which end stands first, read by the sorted call (closed.SORTED_QUESTION): sorted:highest,
# sorted:lowest (language.Rank ``every``, language.Show ``order``)
SLOT_SORTED = "sorted"
KIND_SLOTS |= {SLOT_SORTED}
SLOTS += (SLOT_SORTED,)
# Which way the question says a figure moves from each line to the next (closed.LINE_STEPS, the lines call's): on the sheet
# that holds its changes, a change below or above zero (language.Compare ``stepped``).
SLOT_STEP = "step"
SLOTS += (SLOT_STEP,)
KIND_SLOTS |= {SLOT_STEP}
STEP_FALLS, STEP_RISES = "falls", "rises"
# Several numbers of one line, each in a column of its own, held to one limit (language.CompareEach): limit:<how many of
# them must meet it>, which the sorted call reads of the question ("above 80 in every subject", "a loss in any quarter"),
# and limited:<table>=<their columns>, which a call after it reads of the sheet's (closed.limited_record)
SLOT_LIMIT, SLOT_LIMITED = "limit", "limited"
LIMIT_EVERY, LIMIT_ANY, LIMIT_LEAST, LIMIT_JUST, LIMIT_NONE, LIMIT_MORE, LIMIT_MOST, LIMIT_FEWER, LIMIT_HALF = LIMITS = (
    "every", "any", "least", "just", "none", "more", "most", "fewer", "half")
SLOTS += (SLOT_LIMIT, SLOT_LIMITED)
KIND_SLOTS |= {SLOT_LIMIT, SLOT_LIMITED}
# Two or more figures asked for side by side: several:figures ("the lowest and the highest price", "how many orders and how
# much revenue did each region have") and several:ends (which stands first and which last of one ranking), which the sorted
# call reads of the question, several:each, a figure of each of several items that are columns of the sheet ("the average
# score in each subject"), which the lines call reads, and of_several:<table>=<figures>, which a call after them reads of
# the sheet's columns (closed.several_record; language.Breakdown ``also``, ``by_column``)
SLOT_SEVERAL, SLOT_OF_SEVERAL = "several", "of_several"
SEVERAL_FIGURES, SEVERAL_EACH, SEVERAL_ENDS = "figures", "each", "ends"
SLOTS += (SLOT_SEVERAL, SLOT_OF_SEVERAL)
KIND_SLOTS |= {SLOT_SEVERAL, SLOT_OF_SEVERAL}
# What a line comes to, worked out from several of its columns, read by the amount call (closed.AMOUNT_QUESTION):
# line_amount:<amount>=<table>=<the columns' positions> (language.LineAmount, language.amount_name)
SLOT_LINE_AMOUNT = "line_amount"
AMOUNT_GROSS = "gross"      # units times the price of one, two columns multiplied line by line (RowArithmetic)
AMOUNT_LESS = "less"        # the price after a share of it is taken off
AMOUNT_PLUS = "plus"        # the price with a share of it added
AMOUNT_SHARE = "share"      # the share itself, as an amount
AMOUNT_PROFIT = "profit"    # the price, after its share where one is taken off, less what one cost
LINE_AMOUNTS = (AMOUNT_LESS, AMOUNT_PLUS, AMOUNT_SHARE, AMOUNT_PROFIT)     # the amounts no two columns make
KIND_SLOTS |= {SLOT_LINE_AMOUNT}
SLOTS += (SLOT_LINE_AMOUNT,)
# How the question states an amount below zero (language.Compare below, bounds:below): by its size ("a deficit over 60"), or
# by a comparison of the figure itself ("lower by a dollar or more")
SIZE_BELOW, FIGURE_BELOW = "size", "figure"
# A ratio given for so many of what it is divided by ("nurses per 1,000 people": rate_per:1000), read by the written call
# (closed.RATE_QUESTION): the ratio times that number (language.Stated.per)
SLOT_RATE_PER = "rate_per"
SLOTS += (SLOT_RATE_PER,)
# A number the question writes as a word ("which three states": worded:3), read by the reading call
# (closed.STATED_NUMBER_QUESTION). No program fills it: it says that the question states the number once beside its
# digits ("which three 3-star hotels"), so that a program may read it twice (language.is_sound).
SLOT_WORDED = "worded"
SLOTS += (SLOT_WORDED,)
# What a number the question states says there, read by the compared call (closed.COMPARED_QUESTION): states:3=count. No
# program fills it: it says which comparisons a condition of that number may read, its own first (decoder._Search.ops_of). A
# bound is read from its side; what a cell holds is equal to it or is not; of how many things are asked for, "the top 10"
# are those whose place is 10 or less; a day of a date or an hour is compared by its own conditions.
SLOT_STATES = "states"
STATES_ABOVE, STATES_BELOW, STATES_LEAST, STATES_MOST, STATES_RANGE = "above", "below", "least", "most", "range"
STATES_VALUE, STATES_COUNT, STATES_TIME, STATES_OTHER = "value", "count", "time", "other"
STATES_OPS = {STATES_ABOVE: (GT, GE), STATES_BELOW: (LT, LE), STATES_LEAST: (GE, GT), STATES_MOST: (LE, LT), STATES_RANGE: (GE, LE, GT, LT),
              STATES_VALUE: (EQ, NE), STATES_COUNT: (LE,), STATES_TIME: (), STATES_OTHER: (EQ, NE)}
SLOTS += (SLOT_STATES,)
KIND_SLOTS |= {SLOT_STANDS}
SLOTS += (SLOT_STANDS,)
# The lines told apart by whether a cell lists one item or several, read by the lists call (closed.LISTED_QUESTION):
# listed:one, listed:several, each the comparison and the number of items it keeps (language.CompareLength)
SLOT_LISTED = "listed"
LISTED_ONE, LISTED_SEVERAL = "one", "several"
LISTED = {LISTED_ONE: (EQ, 1.0), LISTED_SEVERAL: (GT, 1.0)}
KIND_SLOTS |= {SLOT_LISTED}
SLOTS += (SLOT_LISTED,)
# The lines whose cell has a mark its column tells its cells apart by ("@ Elm" among "Elm" and "Oak": engine/sheet/values.py
# cell_marks), or has not, read by the marks call (closed.MARK_QUESTION): marked:<column>=with=@, marked:<column>=without=@
SLOT_MARKED = "marked"
MARK_WITH, MARK_WITHOUT = "with", "without"
KIND_SLOTS |= {SLOT_MARKED}
SLOTS += (SLOT_MARKED,)
# What a question makes of the figures one cell writes with dashes between them ("W 27–21", "97-43": CatalogTable.joined),
# read by the figures call (closed.figures_record): figures:part, one of them as a share of them all (language.figures_share),
# and figures:one, the lines whose two are one apart, a number no question need state. And of any two columns, which the lines
# call reads too: figures:apart, how far apart two are, whichever is the higher, as a figure of its own; and the lines kept
# by a figure worked out from them, against a number the question states (language.CompareFigure), figures:lines=-, the one
# less the other, figures:lines=+, the two added, figures:lines=/, the one over the other
SLOT_FIGURES = "figures"
FIGURES_PART, FIGURES_ONE, FIGURES_APART, FIGURES_LINES = "part", "one", "apart", "lines"
KIND_SLOTS |= {SLOT_FIGURES}
SLOTS += (SLOT_FIGURES,)
# The units of measure the units call reads (closed.units_record, held_units_record), each by its name (units.UNITS): the
# unit the question writes a number in, the unit it asks its answer in, and the unit a column's numbers count in. Evidence
# of the kinds list alone, as the kinds call's slots are.
SLOT_IN_UNIT = "in_unit"         # in_unit:3=hours, "longer than 3 hours"; in_unit:1=hours, "more than an hour"
SLOT_ASKED_UNIT = "asked_unit"   # asked_unit:minutes, "the average trip in minutes"
SLOT_HELD_UNIT = "held_unit"     # held_unit:t0.5=minutes, a column whose numbers count minutes
KIND_SLOTS |= {SLOT_IN_UNIT, SLOT_ASKED_UNIT, SLOT_HELD_UNIT}
SLOTS += (SLOT_IN_UNIT, SLOT_ASKED_UNIT, SLOT_HELD_UNIT)
# Groups kept by how many different values of another column they hold, not by their lines (language.Groups under
# KEPT_REPEATED, KEPT_SINGLE or COUNT with a measure), as the units call's question on them reads it. Evidence of the
# kinds list alone.
SLOT_DIFFERENT = "different"     # different:repeated (more than one of them), different:single, different:count (a number the question states)
KIND_SLOTS |= {SLOT_DIFFERENT}
SLOTS += (SLOT_DIFFERENT,)
# How a text the question states stands in the cells it keeps, as the units call reads it (closed.AS_WORDS_QUESTION): as
# words of its own (language.Contains at one of WORDS_AT), never inside a longer word. Evidence of the kinds list alone.
SLOT_AS_WORDS = "as_words"     # as_words:word
AS_WORD = "word"
KIND_SLOTS |= {SLOT_AS_WORDS}
SLOTS += (SLOT_AS_WORDS,)
# How the cells of one line stand, as the cells call reads it (closed.line_cells_record): two of them against each other
# (language.CompareColumns), and what one column says of its line where the question names no value of it (a yes or no
# column's side, a count above zero or none, a cell filled or blank). Each names a whole condition, in place of the
# parts it is made of (language.whole_coordinates, scoring.condition_names). Evidence of the kinds list alone too.
SLOT_CELLS = "cells"     # cells:t0.2=t0.5, cells:t0.2!=t0.5 (the first in the sheet's order), cells:t0.4>t0.3 (a number above another), cells:t0.4>=t0.3 (above it or the same), cells:t0.6<t0.7 (a date before another), cells:t0.6<=t0.7 (on or before it), cells:t0=1 2 - 3 -both>0 (two figures of a line, one of them worked out: the first column less the second above the third, closed.stands_record)
SLOT_SAYS = "says"       # says:t0.3=yes, says:t0.4<0, says:t0.4>0, says:t0.4=0, says:t0.6:filled, says:t0.6:blank
KIND_SLOTS |= {SLOT_CELLS, SLOT_SAYS}
SLOTS += (SLOT_CELLS, SLOT_SAYS)
# The values of one column a question keeps rows by, whole as the among call reads them (closed.among_record): a season's
# months, an age group's ages, a part of the day, a continent's countries, a kind of product's products.
SLOT_AMONG = "among"     # among:t0.1=["june","july"], among:t0.6=[1,2,12], among:t0.6=3..5, among:t0.2=18.. (18 and up), among:t0.2=..17, among:t0.3=pm030405 (a period), among:t0.3=h19-6 (hours)
KIND_SLOTS |= {SLOT_AMONG}
SLOTS += (SLOT_AMONG,)
# The entries a line the question names holds in a column, by which the question keeps the lines that share them, and that
# line's own name, where it means the others alone, after a "!" (closed.shared_record): "who has the same manager as Ana".
SLOT_SHARED = "shared"     # shared:t0.2=["priya shah"], shared:t0.4=p2012, shared:t0.0=!["ana bell"]; written as an among coordinate is
KIND_SLOTS |= {SLOT_SHARED}
SLOTS += (SLOT_SHARED,)
# A figure no column holds, worked out on each line from two of its columns or more, as the worked calls read it
# (closed.worked_record, closed.formula_record): worked:<table>=<its columns by their positions, each operator after what
# it takes>, "1 2 * 3 -" for the first times the second less the third, "1 2 -both" for one less the other of the lines
# that hold both, "1 2 - apart" for how far apart the two are, "1 2 across 3 across average" for the average of the three
# (language.worked_name).
SLOT_WORKED = "worked"
WORKED_OF_BOTH = "both"
WORKED_IN_HUNDREDTHS = "%"
WORKED_APART = "apart"
WORKED_AVERAGE = "average"
KIND_SLOTS |= {SLOT_WORKED}
SLOTS += (SLOT_WORKED,)
# The groups inside which a question asks for the best, the latest or the first few (language.Rank.each), as the cells
# call reads them (closed.EACH_QUESTION): a column, or a stretch of a date column. It names the form of the answer whole,
# which the reading takes for a figure of each group as often as for a ranking. Evidence of the kinds list alone.
SLOT_EACH = "each"     # each:t0.1, each:t0.2=month
EACH_GRAINS = (GRAIN_WEEK, GRAIN_MONTH, GRAIN_QUARTER, GRAIN_YEAR, GRAIN_WEEKDAY, GRAIN_HOUR)     # the stretches of a column of days, and the hours of one of times, offered as such groups
KIND_SLOTS |= {SLOT_EACH}
SLOTS += (SLOT_EACH,)
# The column whose dates put the rows in the order a question takes them from an end of (the latest, the first, the five
# newest, the last but one, or the time between the two ends), as the cells call reads it (closed.ORDERED_QUESTION). The
# reading call takes such a date for what the question filters by and names no measure. It stands beside the measure of a
# ranking of lines, of the few lines a figure is taken from and of the time a column's dates span. And that a ranking
# keeps several lines or groups, which answers with a list, whatever its cells hold: how much likelier the reading holds a
# list than one of them (closed.kinds_scores). Evidence of the kinds list alone, both.
SLOT_ORDERED = "ordered"     # ordered:t0.2
SLOT_SEVERAL_KEPT = "several_kept"     # several_kept:list
KIND_SLOTS |= {SLOT_ORDERED, SLOT_SEVERAL_KEPT}
SLOTS += (SLOT_ORDERED, SLOT_SEVERAL_KEPT)
# The column whose groups a question asks an answer for each of: a figure of each group (a breakdown's key), or the best
# inside each (language.Rank.each). Of the sheets alike, the column of the table that merges them which names each line's
# tab, as the cells call reads it (closed.TABS_QUESTION): the reading call is told that a question that names no tab asks
# about the one in view (closed.TAB_IN_VIEW_CONVENTION) and offers that column with no name. Of any other, the items the
# lines call reads a figure asked for each of (closed.lines_scores). Evidence of the kinds list alone.
SLOT_SPLIT = "split"     # split:f0.0, split:t0.1
KIND_SLOTS |= {SLOT_SPLIT}
SLOTS += (SLOT_SPLIT,)
# What of two cells a condition compares, two of one line (language.CompareColumns.of) or a line's and a named line's
# (language.CompareLine.of), where not their numbers.
CELL_TEXTS, CELL_DAYS, CELL_MOMENTS = "texts", "days", "moments"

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


def worked_group(grain: str | None) -> bool:
    """Whether a key's lines fall under a grain into groups no column lists (GROUP_GRAINS), which the store holds."""
    return grain is not None and grain.partition(":")[0] in GROUP_GRAINS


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
