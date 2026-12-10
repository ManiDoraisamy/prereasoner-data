"""Line roles, in the signal order the evidence gives: printed lines by rule from formulas, arithmetic and style (rules reach them: total recall .81 to .96); header lines by the small line model where rules stall; bands, notes, titles and records by rule from where each line sits."""
from __future__ import annotations


from engine.sheet.grid import Grid
from engine.sheet.line_facts import LABEL_VALUE, OVER_TIE_FIGURES, LineFacts, _no_chance, line_facts, places, says_no_figure, sums_to, unit_of
from engine.sheet.line_model import final_scores, line_features, load_model
from engine.sheet.names import (BAND, HEADER, NOTE, RECORD, S_ABOVE_TABLE, S_ALONE_AFTER_GAP, S_ALONE_AFTER_TOTAL, S_ALONE_BEFORE_HEADER, S_ALONE_LIKE_BAND, S_ALONE_OVER_INDENTED, S_ALONE_OVER_PARTS, S_ALONE_OVER_REPEATS, S_ALONE_STYLED, S_ARITHMETIC_TIE, S_AUTOFILTER_TOP, S_BELOW_TABLE, S_FIGURES, S_FORMULA_CLOSES_BLOCK,
                                S_FORMULA_COMPUTED, S_FORMULA_TOTAL, S_FROZEN_LAST, S_GROUP_TIE, S_JOINED_ABOVE, S_JOINED_BELOW, S_LABEL_VALUE, S_MERGED_OVER_COLUMNS, S_MODEL, S_NAMES_BODY, S_SPANNED_KEY, S_STYLE_OF_HEADER, S_TEXT_LINE, TITLE, TOTAL,
                                V_DATE, V_ERROR, V_MARKER, V_NUMBER, V_PERIOD, V_TEXT)
from engine.sheet.payload import INDENT_STEP
from engine.sheet.values import year_number



def _printed_signals(facts: dict[int, LineFacts]) -> dict[int, list[str]]:
    """Printed total and computed lines, in rule order: a total word beside a figure, a sum of its own column on most of its figures, a computed line closing a block, a figure line that adds up and is set apart by style."""
    printed: dict[int, list[str]] = {}
    for r, f in facts.items():
        if (f.number and not f.real_figures) or f.sequence:
            continue
        signals = []
        if f.formula_major:
            signals.append(S_FORMULA_TOTAL)
        elif f.formula_line and (f.gap_above or f.gap_below or f.bold >= 0.5):
            signals.append(S_FORMULA_COMPUTED)
        elif f.agg_column and f.gap_below:
            signals.append(S_FORMULA_CLOSES_BLOCK)
        if f.arith_ties >= 2 and f.arith_ties * 2 >= f.number and (f.bold_prev or f.fill_prev):
            signals.append(S_ARITHMETIC_TIE)
        elif f.block_ties and f.text <= 2:
            # its figures are their columns' sums since the last such line: a printed total in any language, whatever its label says
            signals.append(S_ARITHMETIC_TIE)
        elif f.group_ties:
            # its figures are their columns' sums over the other lines sharing one of its texts: that group's printed subtotal
            signals.append(S_GROUP_TIE)
        if signals:
            printed[r] = signals
    return printed


def printed_lines(facts: dict[int, LineFacts]) -> dict[int, list[str]]:
    """The printed lines and their signals."""
    return _printed_signals(facts)


def _name_line(f: LineFacts) -> bool:
    """A line that could sit in a header block: labels, no sentence, no figure beyond a few among many labels."""
    if f.wordy > 1 or f.longest > 60 or (f.filled <= 2 and (f.label_value or f.date)):
        return False
    labels = f.text + f.date + f.period + (f.number - f.real_figures)
    if labels < 1 or f.real_figures * 4 > labels:
        return False
    return f.filled >= 2 or f.wide_merge >= 2


_MOST_LINES_ABOVE = 4
_TITLE_ZONE = 15
_JOIN_FLOOR = -3.0
STYLE_FLOOR = -2.0


def grow_blocks(heads: dict[int, list[str]], facts: dict[int, LineFacts], printed: dict[int, list[str]], scores: dict[int, float]) -> dict[int, list[str]]:
    """A header block grows from the lines named: down over adjacent name lines standing over typed cells, up over short name lines and merged group labels. A line the model reads as plainly no name stays out: a list's plain line above a header shows the same shape."""
    heads = dict(heads)
    usable = {r: f for r, f in facts.items() if r not in printed and _name_line(f) and scores[r] >= _JOIN_FLOOR}
    for r in sorted(heads):
        y = facts[r].next
        while y is not None and y - r <= 2 and y in usable and y not in heads and facts[y].real_figures == 0 and facts[y].over_figures >= 0.3 and facts[y].typed_below >= 0.5:
            heads[y] = [S_JOINED_BELOW]
            r, y = y, facts[y].next
    for r in sorted(heads):
        x = facts[r].prev
        lines = 0
        while x is not None and r - x <= 2 and x not in printed and x not in heads and lines < _MOST_LINES_ABOVE:
            f = facts[x]
            over_some = f.wide_merge >= 2 and f.wide_merge < 0.8 * max(1, facts[r].last_col - facts[r].first_col + 1)
            if not (x in usable and f.filled >= 2 and f.longest <= 40) and not (f.filled == 1 and over_some and scores[x] >= _JOIN_FLOOR):
                break
            # A styled header is joined by lines styled like it: the plain lines above a repeated styled header are the last table's records.
            if (facts[r].bold >= 0.5 and f.bold < 0.5) or (facts[r].fill >= 0.5 and f.fill < 0.5):
                break
            heads[x] = [S_MERGED_OVER_COLUMNS if f.filled == 1 else S_JOINED_ABOVE]
            lines += 1
            r, x = x, f.prev
    return heads


_SPAN_LEAST = 3
_PROTECTED = (S_AUTOFILTER_TOP, S_FROZEN_LAST)


def spanned_columns(line: dict) -> set[int]:
    """The columns of each run of one text written into _SPAN_LEAST or more adjacent cells: one value spanning them, as a
    web table's merged cell reads when its text is written into every column it covers ("did not play" across a
    season's won, lost and tied)."""
    cols = sorted(line)
    out: set[int] = set()
    start = 0
    for i in range(1, len(cols) + 1):
        if i < len(cols) and cols[i] == cols[i - 1] + 1 and line[cols[i]].kind == line[cols[i - 1]].kind == V_TEXT and line[cols[i]].value == line[cols[i - 1]].value:
            continue
        if i - start >= _SPAN_LEAST:
            out.update(cols[start:i])
        start = i
    return out


def _cell_shape(cell) -> str | None:
    """What a cell holds, as a record's column holds it: a year apart from other figures (a year names a column as
    often as it fills one); a marker or an error says nothing of its column."""
    if cell.kind in (V_MARKER, V_ERROR):
        return None
    if cell.kind == V_NUMBER:
        return "year" if year_number(cell.value) else V_NUMBER
    return V_DATE if cell.kind in (V_DATE, V_PERIOD) else cell.kind


def _names_apart(grid: Grid, head: int, r: int) -> bool:
    """The header line head names every column line r fills, each by a name of its own: the upper line of a two-level
    header spans the columns its lower line splits, repeating its name over them or leaving them blank (merged)."""
    named = grid.rows[head]
    spanned = spanned_columns(grid.rows[r])
    for c in grid.rows[r]:
        if c in spanned:
            continue
        cell = named.get(c)
        if cell is None or (head, c) in grid.spans and grid.spans[(head, c)] != (head, c):
            return False
        if any(c + step in named and str(named[c + step].value) == str(cell.value) for step in (-1, 1)):
            return False
    return True


def _shaped_like_the_record_below(grid: Grid, facts: dict[int, LineFacts], r: int, below: int) -> bool:
    """Line r holds what the line under it holds, column by column: the same shape of cell wherever both say something,
    on most of the columns r fills (a value spanning columns says one thing of each, and is passed over), and no mark
    set it apart."""
    line, under = grid.rows[r], grid.rows[below]
    spanned = spanned_columns(line)
    own = {c: cell for c, cell in line.items() if c not in spanned}
    compared = 0
    for c, cell in own.items():
        mine, theirs = _cell_shape(cell), (_cell_shape(under[c]) if c in under else None)
        if mine is None or theirs is None:
            continue
        if mine != theirs:
            return False
        compared += 1
    f, g = facts[r], facts[below]
    if (f.bold >= 0.5) != (g.bold >= 0.5) or (f.fill >= 0.5) != (g.fill >= 0.5):
        return False
    return bool(own) and compared >= (1 if spanned else 2) and compared * 2 >= len(own)


def _records_under_the_header(heads: dict[int, list[str]], grid: Grid, facts: dict[int, LineFacts], printed: dict[int, list[str]]) -> dict[int, list[str]]:
    """A block's lowest header line, when the block's top line already names each column it fills apart and it is shaped
    as the record directly under it, is that table's first record (a list's first line read as a second header line holds
    a record's cells: the club, its founding year, its nickname). From the bottom of each block up, while the rule
    holds. On the line model's 2,077 labelled tabs it takes out 2 lines, both labelled records, and no labelled header."""
    heads = dict(heads)
    for r in sorted(heads, reverse=True):
        below = facts[r].next
        if below != r + 1 or below in heads or below in printed or any(signal in _PROTECTED for signal in heads[r]):
            continue
        top = r
        while facts[top].prev in heads and top - facts[top].prev <= 2:
            top = facts[top].prev
        if top != r and (_a_year_over_the_key(grid, top, r) or _names_apart(grid, top, r) and _shaped_like_the_record_below(grid, facts, r, below)):
            del heads[r]
    return heads


def _withheld_records(heads: dict[int, list[str]], grid: Grid, facts: dict[int, LineFacts], printed: dict[int, list[str]]) -> dict[int, list[str]]:
    """A line read as a header alone, between a record of figures under a header and the next record of figures, that
    holds no digit, fills no column those two lines leave empty, names its record where they name theirs (a text where
    both hold one), and writes a mark where both hold a figure, is a record whose values are withheld ("Alaska", "(D)",
    "Suppressed", "(D)" between Alabama's figures and Arizona's), when its marks are no names: one is written twice
    across its columns, or stands in its column among figures on another line. A header names each column apart, once.
    Read as a header, such a line split its table in two and every line above it fell out of the answer ("the total
    establishments of all states" left Alabama out). On the line model's 2,077 labelled tabs it takes out 2 lines, both
    labelled no header, and no labelled header."""
    heads = dict(heads)
    for r in sorted(heads):
        f = facts[r]
        above, below = f.prev, f.next
        if (any(signal in _PROTECTED for signal in heads[r]) or above != r - 1 or below != r + 1 or above in heads or below in heads
                or above in printed or below in printed or not any(h < above for h in heads)
                or f.number or f.date or f.period or not facts[above].real_figures or not facts[below].real_figures):
            continue
        line, up, down = grid.rows[r], grid.rows[above], grid.rows[below]
        if any(c not in up and c not in down for c in line) or any(any(ch.isdigit() for ch in str(cell.value)) for cell in line.values()):
            continue
        figured = [c for c in sorted(line) if c in up and c in down and up[c].kind == V_NUMBER and down[c].kind == V_NUMBER]
        if not figured or not all(says_no_figure(line[c]) for c in figured):
            continue
        if not any(c in up and c in down and up[c].kind == down[c].kind == cell.kind == V_TEXT for c, cell in line.items()):
            continue        # it names no record where the lines around it name theirs: group labels over blocks of figures
        marks = [str(line[c].value).strip().casefold() for c in figured]
        repeated = len(marks) > len(set(marks))
        recurs = not repeated and any(
            x != r and c in grid.rows[x] and str(grid.rows[x][c].value).strip().casefold() == str(line[c].value).strip().casefold()
            and any(cell.kind == V_NUMBER for cell in grid.rows[x].values())
            for c in figured for x in grid.rows)
        if repeated or recurs:
            del heads[r]
    return heads


def _lone_year(grid: Grid, r: int) -> bool:
    """A line holding one cell, a number that reads as a year."""
    line = grid.rows[r]
    if len(line) != 1:
        return False
    cell = next(iter(line.values()))
    return cell.kind == V_NUMBER and year_number(cell.value)


def _a_year_over_texts(grid: Grid, r: int, below: int | None) -> bool:
    """A lone year over a text in its column on the line under it: a section's label (a line for each year over the
    areas rated in it), where a lone year among figures is one of them (a subtotal of 1,946)."""
    if below is None or not _lone_year(grid, r):
        return False
    (c, _), = grid.rows[r].items()
    under = grid.rows[below].get(c)
    return under is not None and under.kind == V_TEXT


def _a_year_over_the_key(grid: Grid, top: int, r: int) -> bool:
    """A lone year, unmerged, under the first column a header names: the label of the section of records it opens (a
    table of rates by area with a line for each year), not a name of that column."""
    if not _lone_year(grid, r):
        return False
    (c, _), = grid.rows[r].items()
    named = grid.rows[top]
    return len(named) >= 2 and c == min(named) and (r, c + 1) not in grid.spans


def _fills_table(grid: Grid, r: int, f: LineFacts, heads: dict[int, list[str]], after_record: bool = False) -> bool:
    """A line standing under the columns of the header above it, and filling enough of them, is a record short of figures, not a note."""
    above = [h for h in heads if h < r]
    if not above or f.filled < 2 or _sets_a_label(grid, r, f, max(above)):
        return False
    named = grid.rows[max(above)]
    if not all(c in named for c in grid.rows[r]):
        return False
    if f.filled >= 3 or (f.filled * 2 >= len(named) and not f.wordy and f.longest <= 60):
        return True
    if f.filled * 2 >= len(named) and _shares_a_value(grid, r, max(above)):
        return True
    # Short cells directly under a record, the first in the table's first column: a record short of its other cells (a
    # member state that only observes), where a note under a table stands apart, writes a sentence or sets a label.
    return after_record and not f.gap_above and not f.wordy and f.longest <= 60 and min(grid.rows[r]) == min(named)


def _sets_a_label(grid: Grid, r: int, f: LineFacts, head: int | None) -> bool:
    """A line that sets a label beside its value ("Source: ..."), as a note under a table does: a label: value text in a
    column where no line between the header head and it holds one. Where the records above hold such texts in that
    column (an album's "Released: ..." details, a route's "H3: weekday service"), they are that column's content."""
    if not f.label_value:
        return False
    if head is None:
        return True
    for c, cell in grid.rows[r].items():
        if cell.kind == V_TEXT and LABEL_VALUE.match(str(cell.value)) and not any(
                head < x < r and c in grid.rows[x] and grid.rows[x][c].kind == V_TEXT and LABEL_VALUE.match(str(grid.rows[x][c].value)) for x in grid.filled):
            return True
    return False


def _shares_a_value(grid: Grid, r: int, head: int) -> bool:
    """A line holding, in some column, a text a line between the header and it holds in that column: it is one of the
    records, however long its other text (a file name of 68 characters), as a note under a table shares no cell value
    with the records above it."""
    texts = {c: str(cell.value).lower() for c, cell in grid.rows[r].items() if cell.kind == V_TEXT}
    for x in grid.filled:
        if head < x < r and any(cell.kind == V_TEXT and texts.get(c) == str(cell.value).lower() for c, cell in grid.rows[x].items()):
            return True
    return False


REPEATED_LABELS_FEWEST = 2


def _over_repeated_labels(grid: Grid, facts: dict[int, LineFacts], heads: dict[int, list[str]], leftmost: int) -> set[int]:
    """Lone labels in the first column whose lines of figures carry, in order, the labels of the lines under another
    lone label: a statistical table's panels ("Doctorate" and "Nondoctorate", each over "All R&D", "Federal R&D",
    "Nonfederal R&D"), each headed by its name. A host that reads style sees the names set in bold; the flat text a
    client sends holds only the repetition, and without it every panel's lines read as one list in which "Nonfederal
    R&D" is five lines. A run is the lines of figures that follow the lone label, each with a key in the first column,
    up to the next lone label; two or more lone labels over the same run of two or more keys are each a panel's name. A
    key is a text, a whole number or a date as written: the NSF's R&D by performer gives "Current $millions" and
    "Constant 2017 $millions" each over the years 1953 to 2023 (fresh dev FD-0441..FD-0444), and read as one list every
    year was two lines."""
    def label(r: int) -> str | None:
        cell = grid.rows[r].get(leftmost)
        if cell is None:
            return None
        if cell.kind == V_TEXT or cell.kind in (V_DATE, V_PERIOD) or (cell.kind == V_NUMBER and float(cell.value).is_integer()):
            return " ".join(str(cell.raw).split()).casefold()
        return None

    runs: dict[int, tuple[str, ...]] = {}
    rows = sorted(facts)
    at = 0
    while at < len(rows):
        r = rows[at]
        f = facts[r]
        at += 1
        if r in heads or f.filled != 1 or f.text != 1 or f.first_col != leftmost or f.longest > 60:
            continue
        run = []
        while at < len(rows):
            x = rows[at]
            under = facts[x]
            if x in heads or under.number + under.date == 0 or label(x) is None:
                break
            run.append(label(x))
            at += 1
        if len(run) >= REPEATED_LABELS_FEWEST:
            runs[r] = tuple(run)
    shared: dict[tuple[str, ...], list[int]] = {}
    for r, run in runs.items():
        shared.setdefault(run, []).append(r)
    return {r for found in shared.values() if len(found) >= 2 for r in found}


PARTS_LEAST = 2     # a lone label heads a breakdown of at least this many lines of figures


def _over_parts(grid: Grid, facts: dict[int, LineFacts], heads: dict[int, list[str]], printed: dict[int, list[str]], leftmost: int) -> set[int]:
    """Lone labels in the key column over a breakdown of the table's whole: the lines of figures under each, down to the
    next such label or a header, add up (sums_to) to a printed line of the table, on at least OVER_TIE_FIGURES of its
    figures and half of them ("Year of construction" over nine periods whose homes add up to "All homes", and again
    "Number of stories", "Major outside wall construction" over theirs: a survey's table of characteristics, each
    label naming the lines under it). A printed line among them (a region over its divisions) is no part of the sum,
    and the tie must be no chance of the table's length (_no_chance). By the arithmetic alone: a record that lacks its
    figures, a lone name among names, adds up to nothing."""
    rows = sorted(facts)
    lone = [r for r in rows if r not in heads and r not in printed and facts[r].filled == 1 and facts[r].text == 1
            and facts[r].longest <= 60 and facts[r].first_col == leftmost]
    if not lone or not printed:
        return set()
    numbers = {r: {c: cell.value for c, cell in grid.rows[r].items() if cell.kind == V_NUMBER} for r in rows}
    totals = [r for r in printed if numbers.get(r)]
    figured = sum(1 for r in rows if numbers[r])
    found: set[int] = set()
    for at, label in enumerate(lone):
        end = lone[at + 1] if at + 1 < len(lone) else None
        parts: list[int] = []
        for r in rows[rows.index(label) + 1:]:
            if r == end or r in heads:
                break
            if r not in printed and numbers[r]:
                parts.append(r)
        if len(parts) < PARTS_LEAST:
            continue
        added: dict[int, float] = {}
        counted: dict[int, int] = {}
        written: dict[int, int] = {}
        for r in parts:
            for c, v in numbers[r].items():
                added[c] = added.get(c, 0.0) + v
                if v:
                    counted[c] = counted.get(c, 0) + 1
                    written[c] = max(written.get(c, 0), places(v))
        for total in totals:
            if parts[0] <= total <= parts[-1]:
                continue
            own = {c: v for c, v in numbers[total].items() if v}
            tied = [c for c, v in own.items() if counted.get(c, 0) >= PARTS_LEAST
                    and sums_to(added.get(c, 0.0), v, counted[c], unit_of(max(written.get(c, 0), places(v))))]
            if (len(tied) >= OVER_TIE_FIGURES and len(tied) * 2 >= len(numbers[total])
                    and _no_chance(figured, [abs(own[c]) / (unit_of(max(written.get(c, 0), places(own[c]))) or 1.0) for c in tied])):
                found.add(label)
                break
    return found


def _over_indented(grid: Grid, facts: dict[int, LineFacts], heads: dict[int, list[str]]) -> set[int]:
    """Lone labels the next line is indented under (the row indents a host sends, engine/sheet/payload.py): the sheet's
    own statement that the lines after it stand under it, with no gap, style, repetition or total to say so, and
    whatever the label's length. A survey's table sets each question over its answers ("feel safe and not fearful of
    who they are or are perceived to be" over "agree or strongly agree", "neither agree nor disagree" ...): five
    questions were bands by their repeated answers, the sixth, past the length a lone label is read to, was a line
    of the fifth's, and its answers stood under the wrong question (HiTab dev, 2026-12-04). The next line begins in
    the label's own column, INDENT_STEP characters or more to its right."""
    indents = grid.tab.row_indents
    if not indents:
        return set()
    found = set()
    for r, f in facts.items():
        if r in heads or f.filled != 1 or f.text != 1 or f.next is None or f.next in heads:
            continue
        if facts[f.next].first_col == f.first_col and indents.get(f.next, 0) >= indents.get(r, 0) + INDENT_STEP:
            found.add(r)
    return found


def assign_roles(grid: Grid, facts: dict[int, LineFacts], heads: dict[int, list[str]], printed: dict[int, list[str]]) -> dict[int, tuple[str, tuple[str, ...]]]:
    """Every line's role given its header and printed lines: bands, notes, titles and records follow from where each line sits."""
    rows = sorted(facts)
    first_head = min(heads) if heads else None
    # Figures are counted from the first header down: a dated title is no figure of the table under it.
    last_figures = None
    for r in rows:
        if (first_head is None or r > first_head) and r not in heads and r not in printed and facts[r].number + facts[r].date > 0:
            last_figures = r
    leftmost = min(f.first_col for f in facts.values())
    panels = _over_repeated_labels(grid, facts, heads, leftmost)
    breakdowns = _over_parts(grid, facts, heads, printed, leftmost)
    indented = _over_indented(grid, facts, heads)
    roles: dict[int, tuple[str, tuple[str, ...]]] = {}
    lone_records: list[int] = []
    for r in rows:
        f = facts[r]
        if r in heads:
            roles[r] = (HEADER, tuple(dict.fromkeys(heads[r])))
            continue
        if r in printed:
            roles[r] = (TOTAL, tuple(printed[r]))
            continue
        styled = f.bold >= 0.5 or f.fill >= 0.5 or f.under >= 0.5 or f.wide_merge > 1
        alone = f.filled == 1 and (f.text + f.period == 1 or _a_year_over_texts(grid, r, f.next)) and f.longest <= 60
        figures = f.number + f.date
        if first_head is None:
            if figures == 0 and f.label_value:
                roles[r] = (NOTE, (S_LABEL_VALUE,))
            elif figures == 0 and f.filled <= 2 and r < rows[min(3, len(rows) - 1)] and (last_figures is not None or r < rows[min(1, len(rows) - 1)]):
                roles[r] = (TITLE, (S_ABOVE_TABLE,))
            elif alone and styled:
                roles[r] = (BAND, (S_ALONE_STYLED,))
            else:
                roles[r] = (RECORD, (S_FIGURES if figures else S_TEXT_LINE,))
            continue
        if r < first_head:
            # A line above the first header holding figures, or filling the columns under it, is a record of a table it has no name for, not a title.
            if not f.label_value and ((f.number >= 1 and f.filled >= 2) or (f.filled >= 3 and f.overlap_below >= 0.5)):
                roles[r] = (RECORD, (S_FIGURES if f.number else S_TEXT_LINE,))
            elif alone and styled and r > rows[0] and facts[f.prev].filled >= 3:
                roles[r] = (BAND, (S_ALONE_STYLED,))
            elif f.label_value:
                roles[r] = (NOTE, (S_LABEL_VALUE,))
            elif rows.index(r) < _TITLE_ZONE:
                roles[r] = (TITLE, (S_ABOVE_TABLE,))
            else:
                # Far from the top, lines above a late header are no title: a list with no header of its own.
                roles[r] = (RECORD, (S_FIGURES if f.number else S_TEXT_LINE,))
            continue
        if r in indented and last_figures is not None and r < last_figures:
            roles[r] = (BAND, (S_ALONE_OVER_INDENTED,))
            continue
        before_head = f.next in heads
        short_band = f.filled <= 3 and figures == 0 and f.longest <= 60 and styled
        if (alone or short_band) and last_figures is not None and r < last_figures:
            following = facts[f.next] if f.next is not None else None
            if not alone or styled:
                roles[r] = (BAND, (S_ALONE_STYLED,))
            elif before_head:
                roles[r] = (BAND, (S_ALONE_BEFORE_HEADER,))
            elif f.gap_above and following is not None and following.filled >= 2:
                roles[r] = (BAND, (S_ALONE_AFTER_GAP,))
            elif f.prev in printed and following is not None and following.number > 0 and following.next not in heads and f.first_col == leftmost:
                roles[r] = (BAND, (S_ALONE_AFTER_TOTAL,))
            elif r in panels:
                roles[r] = (BAND, (S_ALONE_OVER_REPEATS,))
            elif r in breakdowns:
                roles[r] = (BAND, (S_ALONE_OVER_PARTS,))
            else:
                roles[r] = (RECORD, (S_TEXT_LINE,))
                if alone and following is not None and following.number > 0:
                    lone_records.append(r)
            continue
        if last_figures is not None and r > last_figures and figures == 0 and (f.filled <= 2 or f.wordy) and not _fills_table(grid, r, f, heads, roles.get(f.prev, (None,))[0] == RECORD):
            roles[r] = (NOTE, (S_LABEL_VALUE,) if _sets_a_label(grid, r, f, max((h for h in heads if h < r), default=None)) else (S_BELOW_TABLE,))
            continue
        roles[r] = (RECORD, (S_FIGURES if figures else S_TEXT_LINE,))
    _siblings_of_bands(facts, roles, lone_records)
    return roles


def _siblings_of_bands(facts: dict[int, LineFacts], roles: dict[int, tuple[str, tuple[str, ...]]], lone: list[int]) -> None:
    """A lone label over figures, in the column where a lone label the sheet already sets apart as a band stands, is a
    band too: its sibling. A press release's flat CSV keeps its regions as lines of their own ("Northeast" over its
    states, then "South Atlantic", "North Central" ...), with no gap, style or subtotal to set them apart; the first
    stood over the header's code line and was read a band, the others were records, and "the states of the South
    Atlantic region" could only be read as names holding "south" (fresh dev FD-0424, 2026-12-01). By where the lines
    stand alone."""
    if not lone:
        return
    columns = {facts[r].first_col for r, (role, _signals) in roles.items() if role == BAND and facts[r].filled == 1 and facts[r].number + facts[r].date == 0}
    for r in lone:
        if facts[r].first_col in columns:
            roles[r] = (BAND, (S_ALONE_LIKE_BAND,))


def _name_unnamed_bodies(heads: dict[int, list[str]], facts: dict[int, LineFacts], printed: dict[int, list[str]], scores: dict[int, float]) -> None:
    """A body of figures with no header over it takes the name line directly above it, when that line starts its block: a small clean table needs no further evidence."""
    rows = sorted(facts)
    above_is_body = False
    for at, r in enumerate(rows):
        f = facts[r]
        typed = f.real_figures + f.date >= 1 and r not in printed and f.filled >= 2
        if typed and not above_is_body and at and at + 1 < len(rows):
            x = rows[at - 1]
            # A band may sit between a header and its first line of figures.
            if facts[x].filled == 1 and x not in heads and at >= 2:
                x = rows[at - 2]
            more = any(facts[y].real_figures + facts[y].date >= 1 for y in rows[at + 1:at + 6])
            if x not in heads and x not in printed and r - x <= 3 and _name_line(facts[x]) and facts[x].real_figures == 0 and facts[x].over_figures >= 0.3 and more and scores[x] >= _JOIN_FLOOR:
                above = facts[x].prev
                if above is None or x - above > 1 or above in printed or above in heads or facts[above].filled == 1:
                    heads[x] = [S_NAMES_BODY]
        above_is_body = typed or (above_is_body and r in printed)


def repeats_line(here: dict, there: dict) -> bool:
    """Most of a line's cells say what another line says in the same columns."""
    same = sum(1 for c, cell in here.items() if c in there and str(there[c].value).lower() == str(cell.value).lower())
    return same >= max(2, len(here) * 0.6)


def _clear_filter_range(heads: dict[int, list[str]], grid: Grid) -> None:
    """The autofilter names one table: nothing inside its range is a header, unless it repeats the filter's own top line (a printed page's header kept inside the range)."""
    if not grid.tab.autofilter:
        return
    top, _, bottom, _ = grid.tab.autofilter
    named = grid.rows.get(top, {})
    for r in sorted(heads):
        if top < r <= bottom and not repeats_line(grid.rows[r], named):
            del heads[r]


def _styled_like_a_header(heads: dict[int, list[str]], facts: dict[int, LineFacts], grid: Grid, printed: dict[int, list[str]], scores: dict[int, float], threshold: float) -> None:
    """A stacked table's header is often read short: it names a body as the first header does, and its words are as odd as data. Its evidence is the first one's: the same marks set off from the line under it, on the same columns, with text over the first line's columns. Records styled so are rare: the model's score must not rule it out."""
    above: list[int] = []
    for r in sorted(facts):
        f = facts[r]
        if r in heads:
            above.append(r)
            continue
        marks = (f.bold >= 0.5, f.fill >= 0.5, f.under >= 0.5)
        if r in printed or not any(marks) or f.real_figures * 4 > f.filled or f.filled < 2 or not above or scores[r] < threshold + STYLE_FLOOR:
            continue
        after = facts[f.next] if f.next is not None else None
        if after is None or (after.bold >= 0.5, after.fill >= 0.5, after.under >= 0.5) == marks:
            continue
        for h in above[-8:]:
            head = facts[h]
            if (head.bold >= 0.5, head.fill >= 0.5, head.under >= 0.5) == marks and len(grid.rows[r].keys() & grid.rows[h].keys()) >= 0.8 * len(grid.rows[r].keys() | grid.rows[h].keys()):
                heads[r] = [S_STYLE_OF_HEADER]
                above.append(r)
                break


def _figures_outnumber_names(f: LineFacts) -> bool:
    """A line of real figures with fewer names beside them holds data, whatever else it looks like."""
    return f.real_figures >= 3 and f.real_figures > f.text + f.date + f.period + (f.number - f.real_figures)


def header_lines(grid: Grid, facts: dict[int, LineFacts], printed: dict[int, list[str]]) -> dict[int, list[str]]:
    """Header lines with their signals. The autofilter's top line is a header outright (right on 16 of 16 tabs); the line model decides the rest (line_model.py, a sum over named features), and each block then grows over its name lines."""
    tab = grid.tab
    features = line_features(facts, grid)
    heads: dict[int, list[str]] = {}
    top = tab.autofilter[0] if tab.autofilter else None
    if top in facts:
        heads[top] = [S_AUTOFILTER_TOP]
    model = load_model()
    scores = final_scores(facts, grid, features, model)
    for r in sorted(facts):
        if r not in printed and scores[r] >= model["threshold"] and not _figures_outnumber_names(facts[r]):
            heads.setdefault(r, []).append(S_MODEL)
    _styled_like_a_header(heads, facts, grid, printed, scores, model["threshold"])
    if tab.frozen_rows in heads:
        heads[tab.frozen_rows].append(S_FROZEN_LAST)
    elif tab.frozen_rows in facts and _name_line(facts[tab.frozen_rows]):
        heads[tab.frozen_rows] = [S_FROZEN_LAST]     # the last frozen line, when it holds names, is a header outright, as the autofilter's top is
    _name_unnamed_bodies(heads, facts, printed, scores)
    heads = grow_blocks(heads, facts, printed, scores)
    heads = _records_under_the_header(heads, grid, facts, printed)
    heads = _withheld_records(heads, grid, facts, printed)
    _clear_filter_range(heads, grid)
    return heads


def _spanned_key_lines(grid: Grid, facts: dict[int, LineFacts]) -> dict[int, list[str]]:
    """A line whose first text is written across _SPAN_LEAST or more of its first columns, beside a figure: one label
    merged over the columns that name a record, as a web table's footer reads ("Total" across club, city and stadium
    over the mean attendance), so it names no record of its own. Its figures need not add up: a mean, a count or a
    rate is printed there as often as a sum. A mark holding no letter or digit spanning the key ("/" over position,
    nation and number beside "Own Goals") is a no-value mark on a record, no label."""
    out: dict[int, list[str]] = {}
    for r, f in facts.items():
        if f.real_figures < 1:
            continue
        line = grid.rows[r]
        spanned = spanned_columns(line)
        if all(col in spanned for col in range(f.first_col, f.first_col + _SPAN_LEAST)) and any(ch.isalnum() for ch in str(line[f.first_col].value)):
            out[r] = [S_SPANNED_KEY]
    return out


def read_roles(grid: Grid) -> dict[int, tuple[str, tuple[str, ...]]]:
    """Each filled line's role and the signals behind it, in the evidence's order: printed lines by rule, header lines by the line model, the rest by where each line sits. Printed lines come back as TOTAL; the compiler tells subtotals from totals once it knows the table."""
    facts = line_facts(grid)
    if not facts:
        return {}
    printed = _printed_signals(facts)
    for r, signals in _spanned_key_lines(grid, facts).items():
        printed.setdefault(r, []).extend(signals)
    heads = header_lines(grid, facts, printed)
    printed = {r: s for r, s in printed.items() if r not in heads}
    return assign_roles(grid, facts, heads, printed)
