"""The way a column's labels are written: which of them hold another name of their own line and the same words beside it.

"AL Total Migration-US" stands beside the state "AL", "AR Total Migration-US" beside "AR": fifty-one labels, one way of
writing. A long column's labels so written are read once for all of them: whether such a line is one of the kinds the
column tells apart, or stands for several of the others (engine/program/closed.py group_records), and so is a label whose
figures stand far above every other's ("COLORADO STATE" over 297 towns and counties)."""
from __future__ import annotations

from engine.sheet.model import Column, Table
from engine.sheet.names import KEY, LABEL, V_NUMBER, V_TEXT

PLACE = "\N{HORIZONTAL ELLIPSIS}"     # stands in a pattern for the name each label holds
PATTERN_FEWEST = 3        # labels are written one way where this many of them, each with a name of its own, are
NAME_FEWEST = 2           # the shortest name found inside a label: one letter is in every one
FAR_ABOVE = 2.0           # a label's figure stands far above the others' at this many times the next one's
FAR_MOST = 5              # and at most this many labels do


def written_with(label: str, name: str, fewest: int = NAME_FEWEST) -> str | None:
    """The label with ``name`` (``fewest`` characters or more) taken out, or None where it does not hold the name as
    words of its own beside others."""
    held, wanted = label.casefold(), name.casefold()
    if len(wanted) < fewest or len(held) <= len(wanted):
        return None
    at = held.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        if (at == 0 or not held[at - 1].isalnum()) and (end == len(held) or not held[end].isalnum()):
            return f"{label[:at]}{PLACE}{label[end:]}"
        at = held.find(wanted, at + 1)
    return None


def label_patterns(table: Table, column: Column) -> dict[str, str]:
    """{label: the way it is written} of a column's labels that hold a name another text column of their line gives, and
    the same words beside it as PATTERN_FEWEST labels or more do, each beside a name of its own."""
    beside = [other.position for other in table.columns if other is not column and other.col >= 0 and other.role in (KEY, LABEL) and other.kind == V_TEXT]
    if not beside:
        return {}
    ways: dict[str, tuple[str, str]] = {}
    for line in (*table.lines, *table.printed):
        cell = line.cells.get(column.position)
        if cell is None or cell.kind != V_TEXT or not isinstance(cell.value, str) or cell.value in ways:
            continue
        names = sorted({str(other.value) for position in beside if (other := line.cells.get(position)) is not None and other.kind == V_TEXT}, key=lambda name: (-len(name), name))
        held = cell.value.casefold()
        for name in names:
            if len(name) > len(held) or name.casefold() not in held:      # no word of it: folding a text shortens none
                continue
            way = written_with(cell.value, name)
            if way is not None:
                ways[cell.value] = (way, name.casefold())
                break
    names_of: dict[str, set[str]] = {}
    for way, name in ways.values():
        names_of.setdefault(way, set()).add(name)
    return {label: way for label, (way, _name) in ways.items() if len(names_of[way]) >= PATTERN_FEWEST}


def far_above(table: Table, column: Column) -> list[str]:
    """The labels of a column whose figures, added up, stand far above every other label's in some figure column of the
    table: at most FAR_MOST of them, the highest first."""
    out: list[str] = []
    for figure in table.columns:
        if figure.kind != V_NUMBER or figure.col < 0:
            continue
        sums: dict[str, float] = {}
        for line in table.lines:
            label, cell = line.cells.get(column.position), line.cells.get(figure.position)
            if label is not None and cell is not None and label.kind == V_TEXT and cell.kind == V_NUMBER:
                sums[label.value] = sums.get(label.value, 0.0) + float(cell.value)
        order = sorted(sums, key=lambda label: (-sums[label], label))
        for at in range(min(FAR_MOST, len(order) - 1), 0, -1):
            if sums[order[at]] > 0 and sums[order[at - 1]] >= FAR_ABOVE * sums[order[at]]:
                out.extend(label for label in order[:at] if label not in out)
                break
    return out[:FAR_MOST]


__all__ = ["FAR_ABOVE", "FAR_MOST", "PATTERN_FEWEST", "PLACE", "far_above", "label_patterns", "written_with"]
