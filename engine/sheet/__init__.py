"""The sheet compiler: a host's payload (payload.py) to a SheetModel (model.py) of named coordinates (names.py). Nothing in production imports this package until the cut-over."""
from __future__ import annotations

from collections.abc import Mapping

from engine.sheet.compiler import compile_tab
from engine.sheet.families import find_families
from engine.sheet.grid import reads_typed
from engine.sheet.model import SheetModel, TabModel
from engine.sheet.payload import WorkbookPayload, workbook_from_json


def compile_workbook(workbook: WorkbookPayload, typed: Mapping[str, str] | None = None, before: SheetModel | None = None,
                     groups: Mapping[str, Mapping[int, Mapping[str, float]]] | None = None,
                     roles: dict[int, dict] | None = None) -> SheetModel:
    """Every tab's model, in workbook order, and the families across them. typed: text cells the workbook's loading read
    as days or months, cell text -> ISO day or month (engine/program/dates.py); a cell of that text in any tab is read as
    that period and keeps its own text. tab_hash does not hold it: a model compiled with it is not cached by tab.
    before: this workbook's model compiled without typed; a tab holding no text typed reads (grid.reads_typed) compiles
    the same either way, so its model is taken from before as it stands and only the other tabs are compiled again.
    groups: {tab: {sheet column: {value: probability}}} of the key columns whose reading at the workbook's loading says
    which of their values stand for several of the others (engine/program/closed.py group_values); a tab it names is compiled with
    them (compile_tab), every other as without.
    roles: {tab's place: its line roles}, kept by the caller across the compiles of one workbook's loading: each tab
    holding no text typed reads has its lines read once, by the first compile that reads them, and a compile again for
    its groups takes them as read (compile_tab's roles)."""
    groups = groups or {}

    def compiled(at: int, tab) -> TabModel:
        plain = not typed or not reads_typed(tab, typed)     # its grid is the one compiled without typed
        if before is not None and plain and tab.name not in groups:
            return before.tabs[at]
        return compile_tab(tab, typed, groups.get(tab.name), roles.setdefault(at, {}) if roles is not None and plain else None)

    tabs = [compiled(at, tab) for at, tab in enumerate(workbook.tabs)]
    return SheetModel(workbook.name, tabs, find_families(tabs))


__all__ = ["compile_tab", "compile_workbook", "workbook_from_json"]
