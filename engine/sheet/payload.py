"""What a host sends for one workbook: the wire contract of the sheet compiler.

Workbook JSON:  {"name": "<file or spreadsheet name>", "tabs": [<tab>, ...]}, tabs in workbook order, hidden and chart tabs included.

Tab JSON, every row and column index 0-based and relative to the sheet's A1 unless `origin` says otherwise:
  name             string   the tab's name
  sheetType        string   "grid" or "chart"; a chart tab sends no cells
  hidden           bool     the tab is hidden
  rows             array    the used range, a row of cell values each: "" blank; number; boolean; string. A date, time or duration is its serial day number, with its
                            format below. An error is its text ("#REF!"). A formula sends its calculated value here and its text in `formulas`.
  origin           object   {"r","c"} of rows[0][0] in the sheet; omitted means {"r":0,"c":0}. Excel's used range need not start at A1.
  columnFormats    array    one per column: {"f": "<the column's commonest number format over its number cells>", "x": [[row, "<format>"], ...]} for the number cells that differ
  errorCells       array    [[row, col], ...] cells holding a formula error (a host whose error text is not reliable may rely on this; the text in `rows` is read too)
  merges           array    [{"s":{"r","c"}, "e":{"r","c"}}, ...]
  date1904         bool     the workbook counts days from 1904
  formulas         array    [[row, col, "=SUM(B2:B9)"], ...] sparse, in A1 notation, one entry per formula cell
  rowStyles        array    [[row, filled, bold, fill, underline], ...] sparse, only rows where any count is nonzero: of the row's filled cells, how many there are, how many are bold,
                            have a fill other than white or none, are underlined. Read whole or not at all (below).
  styleRead        bool     false: the host read no style for this tab, whatever rowStyles holds. Omitted: rowStyles being present says it was read.
  rowIndents       array    [[row, indent], ...] sparse, only rows whose first filled cell is indented: how far, in characters: the spaces its text begins with, and INDENT_LEVEL for each level
                            of the host's cell indent (Excel's alignment indent). A label indented under another stands under it. Absent: no indent was read, which is no indent.
  besideNumbers    array    [[col, before, after, [[row, rows], ...]], ...] sparse, one entry for each two texts a column's number formats show: what the host shows before and after the
                            numbers of those rows, which `rows` do not hold ("$" and "" of 85 shown as "$85.00"). Absent: none was read, which is none.
  frozenRows       int      rows frozen from the top; 0 if none
  frozenColumns    int      columns frozen from the left; 0 if none
  autofilter       object   {"s":{"r","c"}, "e":{"r","c"}} or null
  hiddenRows       array    [[first, last], ...] inclusive runs hidden by the user or a filter
  hiddenColumns    array    [[first, last], ...] inclusive runs

What each host must add to what it reads today (nothing here changes an add-on yet; Phase 6 does):
  Google Sheets (sheets-addon/Code.js readTab_; all with scope spreadsheets.currentonly). Already sends name, rows, columnFormats, errorCells, merges, date1904.
    formulas        Range.getFormulas, kept sparse.
    rowStyles       Range.getFontWeights, getBackgrounds, getFontLines, compacted to these per-row counts. Never on a time budget: see below.
    frozenRows      Sheet.getFrozenRows; frozenColumns Sheet.getFrozenColumns.
    autofilter      Sheet.getFilter()?.getRange().
    hiddenRows      Sheet.isRowHiddenByUser and isRowHiddenByFilter are per-row calls: batch through the Sheets API or skip on long tabs; absent means none known.
    hiddenColumns   Sheet.isColumnHiddenByUser, per column.
    hidden          Sheet.isSheetHidden. sheetType: Sheet.getType (OBJECT is "chart").
    rowIndents      Sheets holds no cell indent: a label's indent is the spaces its value begins with, which rows already carry.
  Excel (web/public/office/excel/host.js). Already sends rows, merges, date1904; sends `formats` and `errors` matrices, which must compact to columnFormats and errorCells as Sheets does.
    origin          used.rowIndex, used.columnIndex.
    formulas        range.load('formulas'), kept sparse.
    rowStyles       getCellProperties({format:{font:{bold,underline},fill:{color}}}), ExcelApi 1.9.
    frozenRows      worksheet.freezePanes.getLocationOrNullObject, 1.7.
    autofilter      worksheet.autoFilter.getRangeOrNullObject, 1.9.
    hiddenRows      getRowProperties and getColumnProperties, 1.9. hidden: worksheet.visibility. Chart sheets are not in worksheets: sheetType stays "grid".
    rowIndents      getCellProperties({format:{indentLevel}}), ExcelApi 1.9: the pane reads each cell's indent in a tab's first INDENT_COLUMNS columns and sends them as the
                    grid's indents (web/public/office/excel/host.js indentOf; none on a right-aligned cell).
  A client that sends a sheet as CSV text (every client today): engine/tables.py table_grid counts the spaces a line's first cell begins with and adds the cell indent an uploaded
    file's import record carries (indentLevels, web/public/lib/workbook-import.js cellIndents: an .xlsx cell's alignment indent), and gives the record's besideNumbers, which the
    importer reads off the number formats of a file's cells and of a live host's alike (besideNumber).
Absent optional fields mean "not read", which the compiler treats as no signal, never as an error. Only name and rows are required (a chart tab needs only name and sheetType).

An unchanged sheet must keep its model, and style moves header and band decisions (read without style, 11 of 25 reviewed tabs compile differently). So a host never stops reading style when a clock runs out: the rule is the tab's size, not time. At most STYLE_CELL_LIMIT filled cells, a host reads a tab's style whole, retrying across calls if it must, and sends no model until it has; above it, the compiler ignores style whatever is sent, so every host gets the same model. A host that truly read nothing says styleRead: false; TabModel.style_read and tab_hash carry that, so a model built without style is known and replaced, not silently kept.

tab_hash is the one identity of a tab's payload, the key an index caches under. It holds everything the compiler reads, and leaves out the value of a cell that reads the clock or a random draw, whose value moves with no edit (its formula stays in).

Parsing a tab normalizes indices to 1-based sheet rows and columns; everything after this module speaks those.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from engine.sheet.formulas import classify
from engine.sheet.names import FX_VOLATILE, SHEET_CHART, SHEET_GRID

# One level of a host's cell indent, in characters: Excel draws a level about three characters wide.
INDENT_LEVEL = 3
# A label stands under another when it begins at least this many characters to its right: one space before a label is
# typing, no level.
INDENT_STEP = 2

# Above this many filled cells a tab's style is not read. Not yet timed on a live host (sheet_signals.txt section 7 marks those calls unverified); Phase 6 sets it from a measure.
STYLE_CELL_LIMIT = 500_000


@dataclass(slots=True)
class TabPayload:
    """One tab, normalized: rows[i] is sheet row i + 1 with leading blanks for the origin; formulas and styles keyed by 1-based sheet address."""
    name: str
    sheet_type: str = SHEET_GRID
    hidden: bool = False
    rows: list[list] = field(default_factory=list)
    formats: dict[int, str] = field(default_factory=dict)             # 1-based column -> its commonest format
    format_exceptions: dict[tuple[int, int], str] = field(default_factory=dict)   # (row, column) -> a differing format
    error_cells: frozenset[tuple[int, int]] = frozenset()
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)   # (row1, col1, row2, col2)
    date1904: bool = False
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    row_styles: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)   # row -> (filled, bold, fill, underline)
    row_indents: dict[int, int] = field(default_factory=dict)         # row -> how far its first filled cell is indented, in characters; rows not indented are absent
    beside: list[tuple[int, tuple[str, str], int, int]] = field(default_factory=list)   # what the host shows beside a column's numbers: (column, (before, after), first row, last row)
    frozen_rows: int = 0
    frozen_columns: int = 0
    autofilter: tuple[int, int, int, int] | None = None
    hidden_rows: frozenset[int] = frozenset()
    hidden_columns: frozenset[int] = frozenset()
    style_read: bool = False
    units: dict[str, str] = field(default_factory=dict)   # a column's header -> the unit a conversation states for it (engine/dataset_semantics.py)


@dataclass(slots=True)
class WorkbookPayload:
    name: str
    tabs: list[TabPayload]


def _area(area: dict, r0: int, c0: int) -> tuple[int, int, int, int]:
    s, e = area["s"], area["e"]
    return (int(s["r"]) + r0 + 1, int(s["c"]) + c0 + 1, int(e["r"]) + r0 + 1, int(e["c"]) + c0 + 1)


def _runs(runs: list, offset: int) -> frozenset[int]:
    out: set[int] = set()
    for first, last in runs or ():
        out.update(range(int(first) + offset + 1, int(last) + offset + 2))
    return frozenset(out)


def tab_from_json(raw: dict) -> TabPayload:
    """The wire form of one tab as a TabPayload."""
    origin = raw.get("origin") or {}
    r0, c0 = int(origin.get("r", 0)), int(origin.get("c", 0))
    rows = [[""] * c0 + list(row) for row in ([[]] * r0 + list(raw.get("rows") or []))]
    formats: dict[int, str] = {}
    exceptions: dict[tuple[int, int], str] = {}
    for c, column in enumerate(raw.get("columnFormats") or ()):
        if column.get("f"):
            formats[c + c0 + 1] = column["f"]
        for row, fmt in column.get("x") or ():
            exceptions[(int(row) + r0 + 1, c + c0 + 1)] = fmt
    filled_cells = sum(1 for row in rows for value in row if value not in ("", None))
    style_read = bool(raw.get("styleRead", raw.get("rowStyles") is not None)) and filled_cells <= STYLE_CELL_LIMIT
    return TabPayload(
        name=str(raw["name"]),
        sheet_type=raw.get("sheetType") or SHEET_GRID,
        hidden=bool(raw.get("hidden")),
        rows=rows,
        formats=formats,
        format_exceptions=exceptions,
        error_cells=frozenset((int(r) + r0 + 1, int(c) + c0 + 1) for r, c in raw.get("errorCells") or ()),
        merges=[_area(m, r0, c0) for m in raw.get("merges") or ()],
        date1904=bool(raw.get("date1904")),
        formulas={(int(r) + r0 + 1, int(c) + c0 + 1): str(text) for r, c, text in raw.get("formulas") or ()},
        row_styles={int(row[0]) + r0 + 1: (int(row[1]), int(row[2]), int(row[3]), int(row[4])) for row in raw.get("rowStyles") or ()} if style_read else {},
        style_read=style_read,
        row_indents={int(row) + r0 + 1: int(indent) for row, indent in raw.get("rowIndents") or () if int(indent) > 0},
        beside=[(int(c) + c0 + 1, (str(before), str(after)), int(row) + r0 + 1, int(row) + int(rows) + r0) for c, before, after, runs in raw.get("besideNumbers") or () for row, rows in runs],
        frozen_rows=int(raw.get("frozenRows") or 0),
        frozen_columns=int(raw.get("frozenColumns") or 0),
        autofilter=_area(raw["autofilter"], r0, c0) if raw.get("autofilter") else None,
        hidden_rows=_runs(raw.get("hiddenRows"), r0),
        hidden_columns=_runs(raw.get("hiddenColumns"), c0),
        units={str(header): str(unit) for header, unit in (raw.get("units") or {}).items()},
    )


def workbook_from_json(raw: dict) -> WorkbookPayload:
    return WorkbookPayload(str(raw.get("name") or ""), [tab_from_json(tab) for tab in raw.get("tabs") or ()])


def tab_hash(tab: TabPayload) -> str:
    """The identity of a tab's payload: the same for an unchanged sheet read the same way, whatever day it is read."""
    volatile = {at for at, text in tab.formulas.items() if classify(text, *at).kind == FX_VOLATILE}
    rows = [[None if (r, c) in volatile else value for c, value in enumerate(row, 1)] for r, row in enumerate(tab.rows, 1)]
    identity = dict(name=tab.name, sheet_type=tab.sheet_type, hidden=tab.hidden, rows=rows, date1904=tab.date1904, formats=sorted(tab.formats.items()), format_exceptions=sorted(tab.format_exceptions.items()),
                    error_cells=sorted(tab.error_cells), merges=sorted(tab.merges), formulas=sorted(tab.formulas.items()), row_styles=sorted(tab.row_styles.items()), frozen=(tab.frozen_rows, tab.frozen_columns),
                    autofilter=tab.autofilter, hidden_rows=sorted(tab.hidden_rows), hidden_columns=sorted(tab.hidden_columns), style_read=tab.style_read,
                    units=sorted(tab.units.items()))
    if tab.row_indents:     # named only where a tab holds any, so a tab without indent keeps the identity it had
        identity["row_indents"] = sorted(tab.row_indents.items())
    if tab.beside:          # and so without texts beside its numbers
        identity["beside"] = sorted(tab.beside)
    return hashlib.sha256(json.dumps(identity, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


__all__ = ["INDENT_LEVEL", "INDENT_STEP", "SHEET_CHART", "SHEET_GRID", "STYLE_CELL_LIMIT", "TabPayload", "WorkbookPayload", "tab_from_json", "tab_hash", "workbook_from_json"]
