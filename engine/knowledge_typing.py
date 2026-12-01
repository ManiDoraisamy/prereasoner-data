"""The typing evidence of a served request: which knowledgebase table each column of the request's tables joins and
why (engine/knowledge_query.py ``_route_table``, engine/kb_columns.py), captured per serve for the response's
``typing``."""
from __future__ import annotations

from engine.request_state import RequestLocal


class KnowledgeTypingMixin:
    """The per-serve typing record of ``KnowledgeQuery``."""

    FREETEXT_MIN_AVGLEN = 12
    # The serve's typing evidence: per request, as concurrent questions share this object
    # (engine/request_state.py). None outside a serve.
    _typing_run = RequestLocal()

    def begin_typing(self):
        """Open a per-serve buffer for evidence captured by the model typing path."""
        self._typing_run = []

    def take_typing(self):
        """Close the buffer and return deduplicated typing records."""
        run, self._typing_run = self._typing_run, None
        return run or []

    def _emit_typing(self, records):
        """Append records to the active buffer, deduplicated by table and column."""
        buffer = self._typing_run
        if buffer is None or not records:
            return
        seen = {(record["table"], record["column"]) for record in buffer}
        for record in records:
            if (record["table"], record["column"]) not in seen:
                buffer.append(record)
                seen.add((record["table"], record["column"]))
