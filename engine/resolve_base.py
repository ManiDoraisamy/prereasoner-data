"""The world tables beyond the base ones: the extra world-table configs (``word_element``, ``word_state``) registered
on top of KnowledgeTableQuery's (``word_city``/``country``), and the world-column SELECT path taught the element
properties (atomic_number / mass / symbol). Which world table a column joins is engine/kb_columns.py's typed head
(``KnowledgeQuery.route``), not this layer's.
"""
from __future__ import annotations
import json

from engine import knowledge_tables as _wt          # module — we extend its WORLD_COL_SYN in place
from engine.config import DATA_DIR
from engine.knowledge_tables import WORLD_NAMES, KnowledgeTableQuery, csv_table  # noqa: F401  (csv_table re-exported)

DATA = DATA_DIR

# friendly names for the extra world tables (mirrors WORLD_NAMES for the originals)
# word_state -> the qid-keyed knowledgebase."u_s_state" (migrated; docs/notes/naming.md). element/continent remain
# on the friendly name-keyed family.
FRIENDLY15 = {"word_element": "Elements in the World", "word_state": "u_s_state",
              "word_continent": "Continents in the World"}
ALL_FRIENDLY = {**WORLD_NAMES, **FRIENDLY15}

# teach the world-column SELECT path (KnowledgeTableQuery.world_target) about element + state properties, so a
# question can ask for them ("atomic number of …", "the symbol of …"). WORLD_COL_SYN is a process-global the
# planner reads; extending it here only affects the world service.
_wt.WORLD_COL_SYN.update({
    "atomic_number": "atomic_number",
    "mass": "mass", "weight": "mass", "symbol": "symbol",
})


class RoutedQuery(KnowledgeTableQuery):
    """KnowledgeTableQuery + the States/Elements world-table configs."""

    def __init__(self, deploy_dir):
        super().__init__(deploy_dir)
        for fp in sorted(DATA.glob("word_*.json")):
            d = json.loads(fp.read_text(encoding="utf-8"))
            d["table"] = FRIENDLY15.get(d["table"], d["table"])
            for link in d.get("links", []):
                link["to_table"] = ALL_FRIENDLY.get(link["to_table"], link["to_table"])
            self.words[d["table"]] = d         # register the extra world tables alongside the base ones

    @staticmethod
    def _world_aff(col):
        if col == "atomic_number":
            return "INTEGER"
        if col == "mass":
            return "REAL"
        return KnowledgeTableQuery._world_aff(col)
