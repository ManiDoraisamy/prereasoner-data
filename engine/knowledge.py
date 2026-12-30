"""KnowledgeReasoner: the one production entry of a question over a request's tables (engine/server.py).

Every question is read by the own-data path (engine/knowledge_query.py KnowledgeQuery.serve over engine/tables.py
TableQuery: the Decisions path over the request's workbook), connected to what the request's tables reach in the
knowledgebase (``_begin``: the request's links and its tables' preparations). A question longer than one query is
answered through its validated decomposition (``_serve_decomposition``, engine/decomposition.py). An answer very
likely wrong is served at once with its mark and owed the retry (``retry``, engine/retry.py).

serve() also owns one signal for the conversational layer: the PRESENT tag (``_tag_present`` flags a real answer whose
phrasing is emotional or human, so the UI presents it in words). No word list stands before the reader: every
question asked of a sheet is read (until 2026-11-28 a list of English intent words decided first whether a message
was a data question at all; as served it turned away none of 355 dev questions, and no evaluation below it could see
it).
"""
from __future__ import annotations
import re

from engine.calculations import (
    ComputationEvidence,
    assess_calculations,
    calculation_clarify,
    detect_calculations,
    unserved,
)
from engine.calculations.registry import attach_calculation_evidence
from engine.knowledge_query import KnowledgeQuery
from engine.prepared import current_database, request_database
from engine.relations import request_memo
from engine.request_state import request_scope
from engine.sql_schema import SchemaGraph
from engine.tables import PROGRAM_MODEL


class KnowledgeReasoner:
    def __init__(self):
        self.qw = KnowledgeQuery()

    def serve(self, tables, question, sub, as_of=None, emit=None, explicit_fks=(), dataset_semantics=(),
              decomposition=None, active_sheet=None):
        # Questions run concurrently on this one object: the request gets its own database (engine/prepared.py),
        # connections and question text (engine/request_state.py), and its paths derive its tables once
        # (relations.memoized). active_sheet: the tab the client has in view, a table's name, which the own-data
        # path's records name (engine/prepared.py RequestDatabase.active_sheet).
        with request_scope(), request_memo(), request_database(active_sheet):
            try:
                return self._serve(tables, question, sub, as_of=as_of, emit=emit, explicit_fks=explicit_fks,
                                   dataset_semantics=dataset_semantics, decomposition=decomposition)
            finally:
                self.qw.end_request()       # close the resolution connection this request opened

    def retry(self, tables, question, active_sheet=None, as_of=None, explicit_fks=()):
        """The retry of an answer (the person's, or the one a client sends for an answer served very likely wrong): the
        own-data planner's retry (engine/tables.py TableQuery.retry_answer,
        engine/retry.py) on the request's database, over the workbook its links connect (``link_request``, as
        ``_serve`` registers them), so a retried question reads what the request's columns reach."""
        with request_scope(), request_memo(), request_database(active_sheet):
            self.qw.begin_request()
            try:
                self.qw.link_request(as_of, explicit_fks)
                return self.qw.retry_answer(tables, question, explicit_fks=explicit_fks)
            finally:
                self.qw.end_request()

    def settled(self, response, tables, question, active_sheet=None, as_of=None, explicit_fks=()):
        """``response`` (a ``serve`` answer) with the retry it is owed done in process (engine/tables.py
        TableQuery.settled), over the workbook the request's links connect."""
        from engine.tables import owes_retry
        if not owes_retry(response):
            return response
        again = self.retry(tables, question, active_sheet=active_sheet, as_of=as_of, explicit_fks=explicit_fks)
        return again if again.get("result") is not None or again.get("clarify") is True else response

    def prefetch(self, tables, question, as_of=None, active_sheet=None):
        """The own-data reading of ``question`` over ``tables``, made ahead of the request that asks it: the chat
        service sends the typed question while its model's first round runs (engine/server.py), and the round's query in
        the same words finds the reading the process kept (engine/prepared.py kept_reading), or waits for it, where the
        two ran one after the other (1.9 s and 2.3 s at the median, 2026-12-01 to 12-07). It reads as the request's
        probe reads (engine/decomposition.py search_probe), on a request database of its own, and answers nothing."""
        from engine.decomposition import search_probe
        with request_scope(), request_memo(), request_database(active_sheet):
            self._begin(tables, as_of, ())
            search_probe(self.qw, tables, question)

    def _begin(self, tables, as_of, explicit_fks):
        """A request's first steps: its memo, its links, and its tables' preparations started in the background."""
        self.qw.begin_request()             # fresh request-scoped memo for shared-knowledge lookups
        self.qw.link_request(as_of, explicit_fks)   # the own-data path's workbook gains what the request's tables reach
        if tables:
            # The tables' preparations (what their links read) start now, beside the workbook's compile and the
            # probe; a reading through the knowledgebase's links waits for them (engine/prepared.py Preparations.get).
            from engine.deterministic.context import current_analysis_context
            from engine.prepared import prepare_sheets_in_background
            context = current_analysis_context()
            prepare_sheets_in_background(self.qw, tables, context.conversation_id if context else None, vectors=False)

    def _serve(self, tables, question, sub, as_of=None, emit=None, explicit_fks=(), dataset_semantics=(),
               decomposition=None):
        self._begin(tables, as_of, explicit_fks)
        if decomposition:
            current_database().whole = question                             # its parts read the one form of the workbook it needs
            return self._decomposed(tables, question, decomposition, as_of=as_of, explicit_fks=explicit_fks,
                                    dataset_semantics=dataset_semantics)
        self.qw.begin_typing()                                              # capture the per-column typing evidence
        try:                                                                # emitted while this serve prepares
            res = self.qw.serve(tables, question, as_of=as_of, explicit_fks=explicit_fks,
                                dataset_semantics=dataset_semantics)
        finally:
            typing = self.qw.take_typing()
        res = self._tag_present(res, question, tables)
        res = self._verify_calculations(res, tables, question, explicit_fks)
        return self._attach_typing(res, typing)

    def _decomposed(self, tables, question, decomposition, *, as_of=None, explicit_fks=(), dataset_semantics=()):
        """The validated decomposition's answer (``_serve_decomposition``), or the bounded clarification of a proposal
        the engine rejects: the person reads ``reason``; ``detail`` is the model-facing correction the shaper forwards
        so the proposer gets one bounded retry before the orchestrator falls back to the shared terminal
        clarification."""
        from engine.decomposition import DecompositionError
        try:
            return self._serve_decomposition(tables, question, decomposition, as_of=as_of,
                                             explicit_fks=explicit_fks, dataset_semantics=dataset_semantics)
        except DecompositionError as exc:
            return {
                "question": question,
                "clarify": True,
                "reason": "I couldn't run this as one combined analysis. Try asking the parts as separate questions.",
                "detail": str(exc),
                "decomposition_rejected": True,
                "decomposition": decomposition,
                "model": "engine - decomposition rejected",
            }

    def _serve_decomposition(
        self,
        tables,
        question,
        decomposition,
        *,
        as_of=None,
        explicit_fks=(),
        dataset_semantics=(),
    ):
        """Fuse planner-selected leaf ASTs and execute one dual-emitter snapshot."""
        from engine.decomposition import DECOMPOSED_MODEL, build_decomposed_plan, shown_output
        from engine.deterministic.context import (
            current_analysis_context,
            current_execution_record,
        )
        from engine.numeric import wire_rows

        norm, inferred_fks = self.qw.ingest(tables, explicit_fks=explicit_fks)
        schema, _, _ = self.qw.schema(norm, inferred_fks)
        context = current_analysis_context()
        if context is None:
            raise RuntimeError("decomposition requires an analysis execution context")
        catalogs = []
        plan = build_decomposed_plan(
            self.qw,
            context.slug,
            norm,
            inferred_fks,
            decomposition,
            question=question,
            catalogs=catalogs,
        )
        # Execute through the own-data executor: it holds the normalized tables in the request's database and runs
        # the plan through the ONE deterministic executor.
        tablemap = {table["name"]: table for table in norm}
        from engine.tables import StoreNames

        columns, rows = self.qw.execute(
            tablemap, schema, "", deterministic_plan=plan, names=StoreNames(catalogs[0]) if catalogs else None
        )
        record = current_execution_record()
        if record is None:
            raise RuntimeError("decomposed execution did not produce a deterministic record")
        shown = shown_output(plan, columns, rows, catalogs)
        from engine.deterministic.service import answer_heads, overlay_result

        shown = (answer_heads(record, columns, shown[0]), shown[1])
        overlay_result(record, shown[0], wire_rows(shown[1]))
        return {
            "question": question,
            "as_of": as_of,
            "error": None,
            "model": DECOMPOSED_MODEL,
            "decomposition": decomposition,
            "deterministic": {
                key: value
                for key, value in record.items()
                if key not in {"views", "final_sql"}
            },
            "views": record["views"],
            "sql": record["final_sql"],
            "result": {"columns": shown[0], "rows": wire_rows(shown[1])},
            "dataset_semantics": list(dataset_semantics or ()),
        }

    def _verify_calculations(self, res, tables, question, explicit_fks):
        """Apply one gate to every registered calculation intent of the served answer (own-data or decomposed)."""
        if not isinstance(res, dict) or res.get("error"):
            return res
        # A clarification has no number to certify: an unreadable measure, a decomposition request or the retry's
        # word that the sheet cannot answer stands. "total budget in Africa", asked in US dollars, matched no rows
        # and was answered "the selected planner supplied no typed calculation evidence" (Chrome gate, 2026-10-04).
        if res.get("clarify"):
            return res
        if not detect_calculations(question):
            return res
        assessments = tuple(res.get("calculations") or ())
        if not assessments and res.get("model") == PROGRAM_MODEL:
            return res      # the own-data path's reading certifies its calculation (engine/tables.py _serve_ast)
        if not assessments:
            # A route that cannot expose typed arithmetic must fail closed. Its SQL/result may be useful
            # context for clarification, but it is not evidence that a requested calculation occurred.
            graph = SchemaGraph.from_tables(tables or (), explicit_fks or ())
            assessments = assess_calculations(
                question,
                tables,
                graph,
                ComputationEvidence.unverified(),
            )
            assessments = tuple({
                **assessment,
                "planner_fallback": "route supplied no typed calculation evidence",
            } for assessment in assessments)
        if not assessments:
            return res
        attach_calculation_evidence(res, assessments)
        if any(unserved(assessment) for assessment in assessments):
            return calculation_clarify(question, res, assessments)
        return res

    def _attach_typing(self, res, typing):
        """Surface the world-grounding decision: for each column the knowledgebase typing read (engine/kb_columns.py),
        which knowledgebase table named it and whether it grounded to a world table. Additive + best-effort (mirrors
        _tag_present) — an own-data query types nothing, so `typing` is simply absent."""
        if isinstance(res, dict) and typing:
            res["typing"] = typing
        return res

    def _tag_present(self, res, question, tables=None):
        """PRESENT signal: the answer is real, but the phrasing is emotional/human — flag it so the UI routes
        the computed answer + derivation through Gemini to present it in words (derivation still shown in the
        panel). Only when signaled (human tone) — plain data queries stay raw, zero Gemini cost. Best-effort — never
        breaks the answer."""
        try:
            if (isinstance(res, dict) and res.get("result") and not res.get("clarify")
                    and not res.get("error")
                    and self._human_tone(question, tables)):
                res["present"] = True
        except Exception as e:                                              # noqa: BLE001 — never break the answer
            print(f"present flag skipped: {type(e).__name__}", flush=True)
        return res

    def _schema_tokens(self, tables):
        """The set of lowercased word-parts, in any script, of every table/column name (plus a naive
        de-pluralized form)."""
        schw = set()
        for t in (tables or []):
            cols = t.get("columns") or [c.strip() for c in (str(t.get("data", "")).splitlines() or [""])[0].split(",")]
            for nm in [t.get("name", "")] + list(cols):
                for part in re.split(r"[\W_]+", str(nm).lower()):
                    if len(part) > 1:
                        schw.add(part); schw.add(part.rstrip("s"))
        return schw

    # An emotional / opinion / first-person-worry cue. When a question IS a real data query (an answer gets
    # computed) but is phrased like a human talking rather than a query spec, a bare number reads cold — we
    # route the computed answer + derivation through Gemini to PRESENT it in human words. Cheap lexical test;
    # it fires only alongside a real answer, so an occasional false positive just means a warmer reply.
    # Deliberately EMOTIONAL words only. Generic adjectives that double as data values / status / intensifiers
    # ("really", "okay", "ok", "normal", "healthy", "please", "fine") are excluded — they'd fire on plain
    # queries ("rows where status = ok", "really big amounts"). Those still count as opinion INSIDE the
    # "is that/this/it <X>" regex below, where the framing makes them evaluative rather than a data value.
    _HUMAN_CUE = frozenset({
        "worried", "worry", "worrying", "concerned", "concern", "concerning", "hope", "hoping", "afraid",
        "scared", "nervous", "anxious", "stressed", "feel", "feeling", "felt", "believe", "think", "thinking",
        "wonder", "wondering", "curious", "love", "hate", "glad", "sad", "happy", "unhappy", "upset",
        "frustrated", "excited", "surprised", "disappointed", "relieved", "great", "terrible", "awful",
        "amazing", "wonderful", "honestly", "frankly", "confused", "struggling", "overwhelmed", "proud",
        "embarrassed"})
    _HUMAN_RE = re.compile(
        r"\b(i'?m|i am|we'?re|we are|i'?ve|should i|should we|do you think|what do you think|"
        r"is (?:that|this|it) (?:an? )?(?:good|bad|ok|okay|normal|healthy|fine|concerning|"
        r"problem|bad news)|too (?:high|low|expensive|cheap|slow|risky)|"
        r"am i|are we|is my|is our)\b", re.I)

    def _human_tone(self, question, tables):
        """True iff the phrasing carries an emotional / opinion / first-person cue — a cheap signal that a
        computed answer should be PRESENTED in human words rather than shown as a bare table. A cue word that
        is ALSO a schema column/table name ("show me the feeling column") is a DATA reference, not emotion, so
        it doesn't count. The evaluative "is that/this/it <X>" framing counts regardless. Best-effort; on any
        error it FAILS CLOSED (returns False — never force a needless present)."""
        try:
            ql = (question or "").lower()
            if self._HUMAN_RE.search(ql):
                return True
            cues = set(re.findall(r"[a-z']+", ql)) & self._HUMAN_CUE
            if not cues:
                return False
            return bool(cues - self._schema_tokens(tables))      # a cue that names a column is data, not tone
        except Exception:                                        # noqa: BLE001
            return False
