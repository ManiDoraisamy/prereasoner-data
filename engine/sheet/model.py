"""The SheetModel: what the sheet compiler produces and later layers read. Plain dataclasses; every fact traces to cell addresses, every role is a name from engine/sheet/names.py."""
from __future__ import annotations

from dataclasses import dataclass, field

from engine.sheet.formulas import column_letter
from engine.sheet.lists import ListForm
from engine.sheet.names import NOTE
from engine.sheet.values import Period


@dataclass(slots=True)
class Cell:
    """One filled cell, traced to its address. value: a float for a number, an ISO day for a date (None when the text gives no year), the cell's cleaned text otherwise; raw is what the host sent;
    beside: what the host shows before and after a number, by its format alone ("$" and "" of 85 shown as "$85.00")."""
    row: int
    col: int
    raw: object
    kind: str
    value: object
    period: Period | None = None
    format_kind: str = "general"
    formula: str | None = None
    shape: str | None = None
    stray: str | None = None
    beside: tuple[str, str] | None = None

    @property
    def address(self) -> str:
        return f"{column_letter(self.col)}{self.row}"

    @property
    def wrote(self) -> str:
        """What the sheet writes in the cell beside its digits or in their place: its text, or what is shown beside its number; empty of a number alone."""
        return self.raw if isinstance(self.raw, str) else "".join(self.beside or ())


@dataclass(slots=True)
class Line:
    """One line of a tab or of a table. cells is keyed by sheet column on a tab's lines and by the column's position on a table's lines. A label filled down holds the source cell, so it still traces to where it was written."""
    tab: str
    row: int
    role: str
    cells: dict[int, Cell] = field(default_factory=dict)
    signals: tuple[str, ...] = ()
    hidden: bool = False
    section: tuple[str, ...] = ()
    label: str = ""
    scope: tuple[int, int] | None = None     # a printed line's rows, when its formulas say which it reads
    summed: int = 0                          # how many of its innermost sections are the labels of subtotals that add it up, not headings printed over it: a condition names them, no answer shows them


@dataclass(slots=True)
class Column:
    """One column of a table. letter is the sheet's column; name joins the header path, or is the column's letter when nothing names it; header_cells are the addresses the name came from.
    adds: the positions of the figure columns a row total prints the sum (or the mean) of, where its figures show which; empty for a total known only by its formula's shape.
    items: how its cells list several things each (engine/sheet/lists.py), None where a cell is one.
    numbers: what the workbook's loading read its whole numbers with a mark between them to be (lists.NUMBERS), empty where they are one number or it was not asked.
    marks: each mark that tells some of its cells from the others, with where in the cell it stands (values.cell_marks).
    of: the positions of the columns whose cells it is read from: one for a figure or a word of that column's cells and for what a note says of them (engine/sheet/compiler.py), two for a person's first and last name as one (engine/sheet/full_names.py), those a line's one amount stands in one of (either); empty for a column of the sheet's own.
    rolled: of a column worked out for each row from the rows of another tab that name it, what of them it holds, in words (engine/program/rolled.py); empty for every other.
    adds_up: of such a column, the columns of that tab whose figures it adds up, each as (its table, its position); empty where it counts the rows.
    rows_of: of such a column, that tab's table.
    times: what the times it writes say ("4:08", "8:15 AM"; names.TIMES_SAY), empty where it writes none or nothing tells.
    no_year: whether its days are written without a year ("February 21"), and stand in one of no meaning (compiler._days_without_year).
    sent: the name an importer gave it by its letter ("Column F", Grid.letters), which the request's table has for it whatever the sheet's own header says; empty where the importer found the header.
    currencies: whether it says which currency each line's amounts are in, those of the columns it is read from (of), whose cells write several (engine/sheet/currencies.py).
    either: whether it holds the one amount of each line that the sheet writes in one of several columns, those it is read from (of), by which way it goes or which sort it is (engine/sheet/split_amounts.py).
    sure: the probability that its numbers are the ones its cells write, where nothing on the workbook showed it and the loading asked (TabModel.sure); 1.0 for every other column."""
    position: int
    col: int
    letter: str
    name: str
    path: tuple[str, ...] = ()
    header_cells: tuple[str, ...] = ()
    role: str = "label"
    kind: str = "text"
    format_kind: str = "general"
    unit: str = ""
    hidden: bool = False
    filled: int = 0
    distinct: int = 0
    adds: tuple[int, ...] = ()
    items: ListForm | None = None
    numbers: str = ""
    marks: tuple[tuple[str, str], ...] = ()
    sent: str = ""
    times: str = ""
    no_year: bool = False
    of: tuple[int, ...] = ()
    rolled: str = ""
    adds_up: tuple[tuple[str, int], ...] = ()
    rows_of: str = ""
    currencies: bool = False
    either: bool = False
    sure: float = 1.0

    @property
    def called(self) -> tuple[str, ...]:
        """The names a request may call it by: its own, and the one it was sent under."""
        return (self.name, self.sent) if self.sent else (self.name,)


@dataclass(frozen=True, slots=True)
class TimesRead:
    """What the workbook's loading read of a column of times (engine/program/closed.py time_records). say: what they say
    (Column.times), empty where it is not settled. since: the sheet column whose times say when what ends at this
    column's began, or None."""
    say: str = ""
    since: int | None = None


@dataclass(slots=True)
class Axis:
    """Peer columns: months across, hours across, columns under one group label. Printed in sheet order; positions index Table.columns."""
    kind: str
    name: str
    positions: tuple[int, ...]


@dataclass(slots=True)
class Stray:
    """A cell that does not fit its column's type, set apart by kind and never lost."""
    address: str
    tab: str
    row: int
    position: int
    kind: str
    raw: object


@dataclass(slots=True)
class Context:
    """What a table's surroundings say: tab name, title lines, as-of date, unit, each with the address it came from."""
    tab: str
    titles: tuple[tuple[str, str], ...] = ()      # (address, text)
    as_of: Period | None = None
    as_of_address: str = ""
    unit: str = ""
    unit_address: str = ""


@dataclass(slots=True)
class Note:
    """A label: value line outside a table: a one-line table."""
    tab: str
    row: int
    label: str
    value: Cell | None
    address: str


@dataclass(frozen=True, slots=True)
class Said:
    """One thing the lines around a tab's tables say (engine/sheet/footnotes.py): its words, the sign it explains ("" for
    none), the cell its words begin in, the sign as the note writes it, the role of its line (a title's or a note's), and
    what carries its sign in the tab's tables: headers and cells as the sheet writes them ("Belgium \\3")."""
    text: str
    sign: str
    cell: Cell
    written: str = ""
    role: str = NOTE
    of: tuple[str, ...] = ()


@dataclass(slots=True)
class Table:
    """One table of a tab. lines holds its records, printed its subtotal and total lines (searchable, never summed). bands lists the section labels in sheet order. first_row and last_row bound the body; header_rows may be empty."""
    tab: str
    index: int
    name: str
    columns: list[Column]
    lines: list[Line]
    printed: list[Line]
    header_rows: tuple[int, ...]
    first_row: int
    last_row: int
    context: Context
    bands: tuple[tuple[int, str], ...] = ()
    axes: tuple[Axis, ...] = ()
    strays: tuple[Stray, ...] = ()
    repeated_header_rows: tuple[int, ...] = ()
    spacers: tuple[int, ...] = ()                 # its lines that hold nothing beside their number but marks, left out as the blank lines of a print (compiler._spacers)
    block: int = 0                                # 0, or which side-by-side block of the rows
    wrapped: bool = False                         # some of its cells do not stand where their line and column say: a list the sheet breaks into blocks side by side, laid out as one, its lines' numbers those of the lines laid out (wrapped.py), or labels stepped over several columns, set in the first (compiler._in_one_column); its cells keep their addresses
    stated: dict[int, dict[str, float]] = field(default_factory=dict)     # {position: {value: probability}} the loading's group question holds summaries of a key column's others, where a line holding one was printed (S_KEY_STATED)
    totals: dict[int, tuple[str, ...]] = field(default_factory=dict)     # {position: values} a key column's values whose lines the sheet's own figures show to add up its others', by the key (S_KEY_TIE) or by the block they close
    signed: dict[str, tuple[str, ...]] = field(default_factory=dict)     # {a note's words: the headers and cells that carry its sign, as the sheet writes them} (footnotes.explained)


@dataclass(slots=True)
class MemberOverlap:
    """How much of one family member's lines also sit in the other members: repeated is their share; inside names the members holding at least 90% of them."""
    member: str
    lines: int
    repeated: float
    inside: tuple[str, ...] = ()


@dataclass(slots=True)
class Family:
    """Tables of one schema merged into one table, the member's name as a column: months on their own tabs, or repeated side-by-side blocks. basis says what matched them. overlap says what adding across the members would count twice: one list sorted two ways, or a tab that is the sum of the others. adds_twice is true when a member of 10+ lines sits at least 90% in the others: a program adding across such a family asks which member is meant (Phase 2). as_of and unit stay on each member's own table."""
    name: str
    basis: str
    members: tuple[tuple[str, int], ...]          # (tab, table index)
    table: Table
    overlap: tuple[MemberOverlap, ...] = ()
    adds_twice: bool = False
    held: tuple[dict[int, int], ...] = ()         # each member's columns, in the members' order: {position: its position in the merged table}


@dataclass(slots=True)
class TabModel:
    """One compiled tab. lines covers every row down to the last filled one, blanks included."""
    name: str
    sheet_type: str
    hidden: bool
    lines: list[Line]
    tables: list[Table]
    notes: list[Note]
    hidden_columns: tuple[int, ...] = ()
    style_read: bool = True                       # the host read this tab's style whole; False: read none (payload.py)
    said: tuple[Said, ...] = ()                   # what its titles and notes say, each with what carries its sign (footnotes.py)
    marks: dict[int, str] = field(default_factory=dict)       # sheet column -> the mark before its numbers' decimals, or what else its whole numbers with a mark between them are (grid.py Grid.told)
    open: dict[int, tuple[str, tuple[str, ...]]] = field(default_factory=dict)     # -> what nothing on the workbook says of its numbers (Grid.open)
    sure: dict[int, float] = field(default_factory=dict)      # -> the probability of a mark the loading asked for (engine/program/closed.py column_marks)
    told: tuple = field(default=(), repr=False, compare=False)     # what its compile was told of it beside its cells (compile_workbook)


@dataclass(slots=True)
class SheetModel:
    """One compiled workbook."""
    name: str
    tabs: list[TabModel]
    families: list[Family]
