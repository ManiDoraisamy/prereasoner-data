"""A catalog table's targets: what a question's words can link to (the table, its columns, the values of its text
columns, its printed lines' labels, its bands), and the program coordinates each one fills.

The stock reading (engine/program/stock.py) scores each target by its similarity to the question's phrases. A target's
order is read from the table's own words, so it does not depend on the sheet's order.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from engine.program.catalog import CatalogTable
from engine.program.index import index_of
from engine.program.language import Col
from engine.program.names import SLOT_FILTER, SLOT_KEY, SLOT_LINE, SLOT_MEASURE, SLOT_SECTION, SLOT_SHOWN, SLOT_TABLE, SLOT_VALUE, coordinate
from engine.sheet.names import F_DATE, V_NUMBER

T_COLUMN = "column"
T_VALUE = "value"
T_LINE = "line"
T_BAND = "band"
T_TABLE = "table"
VALUE_TOKENS = 12_000     # a workbook's value targets, in the reader's tokens: its first question's encoding stays well inside a minute on Cloud Run's CPU


@dataclass(frozen=True, slots=True)
class UnitsConfig:
    """How many of a column's values a table lists as targets."""
    value_cap: int = 2000


@dataclass(frozen=True, slots=True)
class Target:
    """What a question's words can link to. text is what rules and the program call it: a value's or label's fold, a column's name."""
    table: str
    kind: str
    position: int
    text: str

    @property
    def key(self) -> tuple[str, str, int, str]:
        return (self.table, self.kind, self.position, self.text)

    def coordinates(self) -> tuple[str, ...]:
        """The program coordinates this target's link fills."""
        if self.kind == T_COLUMN:
            name = Col(self.table, self.position).name
            return (coordinate(SLOT_MEASURE, name), coordinate(SLOT_KEY, name), coordinate(SLOT_SHOWN, name), coordinate(SLOT_FILTER, name))
        if self.kind == T_VALUE:
            return (coordinate(SLOT_VALUE, Col(self.table, self.position).name, self.text),)
        if self.kind == T_LINE:
            return (coordinate(SLOT_LINE, self.table, self.text),)
        if self.kind == T_BAND:
            return (coordinate(SLOT_SECTION, self.table, self.text),)
        return (coordinate(SLOT_TABLE, self.table),)


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=8).hexdigest()


def lists_values(table: CatalogTable, column) -> bool:
    """Whether a column's values are targets: a text column's are, not a number's or a day's."""
    return not (column.kind == V_NUMBER or table.is_date_column(column.position) or column.format_kind == F_DATE)


def targets_of(table: CatalogTable, config: UnitsConfig) -> list[Target]:
    """Everything a word can link to on one table, in an order read from the words themselves: the table, its columns by position, the values of its text columns, its printed lines' labels, its bands. Over value_cap distinct values, a column keeps those with the lowest digests; rules still reach the rest."""
    out = [Target(table.id, T_TABLE, -1, "")]
    index = index_of(table)
    for column in table.columns:
        out.append(Target(table.id, T_COLUMN, column.position, column.name))
    for column in table.columns:
        position = column.position
        if not lists_values(table, column):
            continue
        values = sorted(index.value_lines[position])
        if len(values) > config.value_cap:
            values = sorted(sorted(values, key=_digest)[:config.value_cap])
        out.extend(Target(table.id, T_VALUE, position, value) for value in values)
    out.extend(Target(table.id, T_LINE, -1, label) for label in sorted(index.printed_labels) if label)
    out.extend(Target(table.id, T_BAND, -1, band) for band in sorted(band for band in index.bands if band))
    return out


def bounded_targets(tables: list[CatalogTable], config: UnitsConfig, tokens, bound: int = VALUE_TOKENS) -> dict[str, list[Target]]:
    """Each table's targets (targets_of), a workbook's value targets held to `bound` tokens as `tokens` counts them (a
    list of texts -> each one's tokens, as the reader reads it). The table, its columns, its printed lines' labels and
    its bands are always kept. The bound is shared equally among the workbook's text columns: a column whose values
    cost less than its share keeps them all and leaves the rest to the others, until every column left costs more than
    an equal share of what remains, and each of those keeps its values in value_cap's digest order while they fit that
    share. So the rule reads no word and no column's name, a column's values under a smaller bound are a prefix of
    those under a larger, and a workbook under the bound reads every value; a value beyond it that a question writes
    whole is a target of that question's reading (engine/program/stock.py stated_values), and rules still reach the
    rest."""
    held = {table.id: targets_of(table, config) for table in tables}
    costs: dict[tuple[str, int], list[tuple[str, str, int]]] = {}
    for table in tables:
        values = [target for target in held[table.id] if target.kind == T_VALUE]
        for target, cost in zip(values, tokens([target.text for target in values]) if values else ()):
            costs.setdefault((table.id, target.position), []).append((_digest(target.text), target.text, cost))
    if sum(cost for column in costs.values() for _, _, cost in column) <= bound:
        return held
    order = {key: sorted(column) for key, column in costs.items()}
    kept: dict[tuple[str, int], set[str]] = {}
    left, budget = sorted(order), bound
    while left:
        share = budget // len(left)
        under = [key for key in left if sum(cost for _, _, cost in order[key]) <= share]
        if not under:
            break
        for key in under:
            kept[key] = {text for _, text, _ in order[key]}
            budget -= sum(cost for _, _, cost in order[key])
        left = [key for key in left if key not in under]
    for key in left:
        share, spent, texts = budget // len(left), 0, set()
        for _, text, cost in order[key]:
            if spent + cost > share:
                break
            spent += cost
            texts.add(text)
        kept[key] = texts
    return {table_id: [target for target in targets if target.kind != T_VALUE or target.text in kept[(table_id, target.position)]]
            for table_id, targets in held.items()}


__all__ = ["T_BAND", "T_COLUMN", "T_LINE", "T_TABLE", "T_VALUE", "Target", "UnitsConfig", "VALUE_TOKENS", "bounded_targets", "lists_values", "targets_of"]
