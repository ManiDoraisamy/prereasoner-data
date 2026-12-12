"""KnowledgeQuery — the UNIFIED ENCODER wired into the LIVE /api/knowledge path, end to end.

This realizes the unified-encoder objective in production (not just /api/dimension analyze):
  * OPERATOR + OPERAND from the metric space  — inherited EncoderQuery.read_op_all;
    the delegate (aggregate / pure world-join) path is EntityQuery.serve, which calls THIS read_op_all via MRO.
  * MAPPING AND BRIDGE TABLES in the request's database (engine/prepared.py; the thesis: "an interpretable model is
    a database"):
      "<t>_<column>-<kb table>_<column>" = one routed column's mapping (cell -> world key + country), via bge +
                                       knowledgebase.words, listed in _mappings (exact entity resolution;
                                       same-space NOT required — the join is on a string key).
      "<t> unconnected to knowledgebase" = a unified-encoder vector(896) per free-text cell
                                       (remarks, notes, …),
                                       so a free-text MEANING is kept as an embedding.
  * HYBRID structured+semantic query — "who complained about bad delivery in France" =
        connected:   country = 'France'                      (world join, bge-resolved)
      + unconnected: remarks <=> embed('bad delivery')       (cosine distance, UNIFIED encoder both sides)
    The predicate vector and the stored column vectors come from the SAME unified encoder (EncoderQuery._encode),
    so the distance is a valid same-space cosine — the reason the encoder had to be unified first.

Class graph:  KnowledgeQuery(EncoderQuery, KnowledgeBridgeMixin, EntityQuery)
  The bridge mixin owns the bridges and the hybrid search; this module owns routing, planning,
  clarification, request orchestration, and what a table is prepared with (``prepare_table``).
    - read_op_all / read_op_model  resolve to EncoderQuery (the metric-space operator), NOT keywords.
    - serve / meaning_filter / _world_joins / _resolve  resolve to EntityQuery (the world machinery + bge); route
      (which world table a column joins: the typed head, engine/kb_columns.py) is this module's.
    - schema / _encode / _layers  resolve to TableQuery, but run on the UNIFIED qwen (overlaid in __init__).
"""
from __future__ import annotations
import os
import re

import numpy as np

from engine.answer_presentation import unmatched_names
from engine.config import DATA_DIR
from engine.entities import EntityQuery, PLACE_TYPES, TYPE_TO_FRIENDLY, WORLD_TABLE_TYPE
from engine.dataset_semantics import is_synthetic_currency_column
from engine.embeddings import Embedder, demonym_stems, normalize_surface
from engine.prepared import (current_database, decimal_cursor, encode_city_vector, preparations, read_labels,
                             stored_value)
from engine.tables import qident
from engine.encoder_overlay import EncoderQuery, load_encoder
from engine.knowledge_bridges import KnowledgeBridgeMixin
from engine.knowledge_typing import KnowledgeTypingMixin
from engine.knowledge_tables import COUNT_CUE
from engine.closed_class import (
    EXCLUSION_CUES, action_words, closed_class_words, degree_words, measure_participles, measured_rows,
    noun_words,
)
from engine.currency_intent import (
    currency_conversion_target, currency_conversion_words, currency_rate_attribute,
)
from engine.calculations import calculation_clarify
from engine.numeric import parse_decimal
from engine.sql_expansion import SHARE_WORDS
from engine.sql_schema import SchemaGraph, canon, is_surrogate_key
from engine.query_contract import (DROPPED_PART_MODEL, QUANTITY_WORDS, UNMATCHED_NAMES_MODEL, UNREADABLE_MEASURE_MODEL, Coverage, lexical_words,
                                   figured_cells, unreadable_measure_violation, unreadable_operand)
from engine import request_timing

# The order a non-geo entity lookup breaks a tie in: the name's primary entity, then the lowest numeric QID.
_QID = re.compile(r"Q[0-9]+")          # a knowledgebase entity's key, as its item-valued columns store it


def _row_type(split):
    """A composite column's typing evidence: the share of its distinct cells a row type reads (``composite``) and each
    form with its fields' types (``row_type``), or nothing for a column of one value a cell."""
    if not split:
        return {}
    return {"composite": split["share"],
            "row_type": [{"form": form["form"], "cells": form["cells"], "fields": form["fields"]} for form in split["forms"]]}


_ENTITY_TIE_BREAK = "is_primary IS TRUE DESC, length(qid), qid"
# How many of the names a non-geo answer could not match it lists.
UNMATCHED_NAMES_SHOWN = 5
def unmatched_rows(table, column, rows, matched, own_filters, entity):
    """The uploaded rows a non-geo world answer leaves out because their entity matched no knowledgebase entity.

    ``rows`` are the rows of ``table`` that name an entity in ``column``, and ``matched`` says, row by row,
    whether that entity resolved. Only the rows the uploaded-value filters keep could have been counted, so
    only those are reported; the filters are compared as the shared plan compares them, LOWER(cell) =
    LOWER(value), by its own operators. Returns None when every such row matched, else the count, the rows
    it is out of, and the first UNMATCHED_NAMES_SHOWN distinct names in row order."""
    from engine.deterministic.operators import EQ, LOWER
    columns = table["columns"]

    def cell(row, index):
        return str(row[index]) if index < len(row) and row[index] is not None else ""

    filters = [(columns.index(name), str(value)) for owner, name, value in own_filters if owner == table["name"]]
    kept = [(row, hit) for row, hit in zip(rows, matched, strict=True)
            if all(EQ(LOWER(cell(row, index)), LOWER(value)) for index, value in filters)]
    missed = [row for row, hit in kept if not hit]
    if not missed:
        return None
    index = columns.index(column)
    names = list(dict.fromkeys(cell(row, index).strip() for row in missed))
    return {"table": table["name"], "column": column, "entity": entity, "rows": len(missed), "of": len(kept),
            "names": names[:UNMATCHED_NAMES_SHOWN], "more": len(names) - len(names[:UNMATCHED_NAMES_SHOWN])}


def unmatched_clarification(question, unmatched, label):
    """The decline when most of the rows an answer could count named no knowledgebase entity
    (``unmatched_rows``; DECISIONS.md, 2026-10-02), or None when most matched. The non-geo lookup and the composed
    world join both decline in these words."""
    if not unmatched or 2 * unmatched["rows"] <= unmatched["of"]:
        return None
    return {"question": question, "as_of": None, "clarify": True, "result": None, "error": None,
            "reason": (f"{unmatched['rows']} of the {unmatched['of']} {label} names in your sheet could "
                       f"not be matched to a known {label} ({unmatched_names(unmatched)}), so an answer "
                       "would leave most of them out"),
            "unmatched": unmatched,
            "model": UNMATCHED_NAMES_MODEL}


def _cos(a, b):
    a = np.asarray(a, np.float32); b = np.asarray(b, np.float32)
    return float(a @ b / ((np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9))


def _is_num(v):
    try:
        parse_decimal(v); return True
    except (ValueError, TypeError):
        return False


def _coverage_sql(response):
    """Coverage needs all emitted stages, including filters before the final reduction."""
    response = response or {}
    program = (response.get("deterministic") or {}).get("sql") or {}
    return program.get("source") or response.get("sql")


def verify_nonempty(res, question):
    """An aggregate over ZERO matching rows is not an answer.

    SQL returns a single all-NULL row for SUM/AVG/MIN/MAX over an empty relation, which rendered as
    [['']] and was returned with no clarify -- 'total budget in Africa' on a dataset with no African
    row looked exactly like a real answer. That blank is also what let a mis-routed world join fail
    SILENTLY rather than visibly (2026-09-08); an own-data filter matching nothing already clarifies,
    and this makes the aggregate path agree.

    It lives on KnowledgeQuery.serve because that is the ONE terminal every caller shares: evaluators
    call it directly, and compose keeps this delegate authoritative -- a composed re-expression only
    stands when it reproduces the delegate's answer, so a delegate clarify propagates.

    The aggregate test uses the TYPED evidence the planner already publishes (each output expression
    carries `aggregate_functions`), never the SQL text, and never `column_provenance` -- provenance is
    attached by provenance.decorate_response AFTER serve returns, so keying on it silently never fires.
    Narrow by construction: every output must be an aggregate and every cell empty, so a plain SELECT
    is untouched and COUNT -- which yields 0, never NULL -- stays a real answer.
    """
    if not isinstance(res, dict) or res.get("clarify") or res.get("error"):
        return res
    rows = (res.get("result") or {}).get("rows")
    if not rows or len(rows) != 1 or any(cell not in (None, "") for cell in rows[0]):
        return res
    outputs = [out for branch in ((res.get("computation") or {}).get("branches") or ())
               for out in (branch.get("outputs") or ())]
    if not outputs or not all(out.get("aggregate_functions") for out in outputs):
        return res                      # no typed proof this is an aggregate -> never second-guess it
    # An unmet calculation explains the empty aggregate: with no exchange rate for the day, a conversion to US
    # dollars drops every row, and "No rows in your data match" hid the reason (Community launch test, 2026-10-08).
    unmet = [row for row in res.get("calculations") or () if row.get("status") != "satisfied"]
    if unmet:
        from engine.calculations import calculation_clarify
        return calculation_clarify(question, res, unmet)
    # The reason is the reply a user reads (engine/answer_presentation.py), so it names the aggregate
    # in their words: "no rows matched, so there is nothing to SUM" was the whole answer (2026-10-04).
    named = " or ".join(dict.fromkeys(
        _AGGREGATE_WORDS.get(str(fn).upper(), "result")
        for fn in sorted({str(fn) for out in outputs for fn in out["aggregate_functions"]})))
    return {"question": question, "as_of": res.get("as_of"), "clarify": True,
            "result": None, "error": None, "original_sql": res.get("sql"),
            "reason": (f"No rows in your data match this question, so there is no {named} to report. "
                       "Did you mean a different name, place or date?"),
            "model": "engine - clarify (the query matched no rows)"}


_AGGREGATE_WORDS = {"SUM": "total", "AVG": "average", "MIN": "minimum", "MAX": "maximum", "COUNT": "count"}


def _calculation_coverage_words(calculations):
    """Words realized structurally by a satisfied typed calculation.

    Coverage normally checks that content words appear in SQL as identifiers, literals, or resolved
    entities. Direction words instead become AST operators: "after discount" becomes ``1 - rate``.
    Claim them only after the calculation verifier succeeds, and only for that operation, so a time
    predicate such as "after 2024" cannot disappear under a global stop-word rule.
    """
    claimed = set()
    for calculation in calculations or ():
        if calculation.get("status") != "satisfied":
            continue
        operation = calculation.get("operation")
        if operation in {"subtract_rate", "add_rate", "apply_rate"}:
            claimed.update({"based", "basis"})
        if operation == "subtract_rate":
            claimed.update({
                "after", "subtract", "subtracting", "subtracted", "deduct", "deducting",
                "deducted", "reduce", "reducing", "reduced", "apply", "applying", "applied", "net",
            })
        elif operation == "add_rate":
            claimed.update({
                "add", "adding", "added", "plus", "including", "inclusive", "with", "gross",
            })
        elif operation == "apply_rate":
            claimed.update({"apply", "applying", "calculate", "calculating", "compute", "computing"})
    return claimed


# Words for the spreadsheet itself rather than its data ('Count all non-empty Order ID rows below
# the header'): never a row filter, a world entity, or free text to search for.
# The hybrid search's and the coverage gate's function words (``_residual_words``, ``_uncovered``, ``_clarify``).
STOP = {"who", "what", "which", "show", "list", "find", "get", "the", "a", "an", "in", "of", "for", "with",
        "about", "did", "do", "we", "is", "are", "to", "complained", "complain", "had", "have", "that", "and",
        "from", "me", "all", "on", "by"}
_SPREADSHEET_WORDS = frozenset({
    "row", "rows", "column", "columns", "cell", "cells", "sheet", "sheets", "spreadsheet",
    "header", "headers", "blank", "empty", "non", "data",
})

# Words that ask for a computation: an aggregate or an extreme. The operator realizes them, so a question that
# uses one asks for a number or a ranking, and the semantic search (rows listed by similarity) never answers
# it. The operator readout models only COUNT/SUM/AVG; 'What is the highest amount paid?' went unread once the
# readout stopped counting articles, and 'paid' alone would have sent it to the search (2026-09-27). An adverb
# that asks for the total is one of them: 'the total population of these cities combined' was declined as
# having dropped 'combined' (2026-09-28).
_OPERATOR_WORDS = frozenset({
    "many", "much", "number", "average", "avg", "mean", "total", "sum", "count", "per", "each",
    "highest", "lowest", "largest", "smallest", "most", "least", "maximum", "minimum", "max", "min",
    "top", "bottom", "combined", "altogether", "overall",
})

# Question and aggregate words are realized by the OPERATOR, not by a filter: they are never a world entity
# (excluding them stops _best_world_entity from matching 'how'/'many' to a town and reporting a COUNT query as
# having "dropped" them, which hijacked 'how many ... in France' to clarify), and never free text to search
# for. The world ENTITY-TYPE nouns (cities, countries, ...) NAME the resolved type, never a filter value, so
# 'total amount for CITIES in France' must not report 'cities' dropped.
_QUERY_WORDS = _OPERATOR_WORDS | frozenset({
    "how", "list", "show", "give", "find", "get", "what", "which", "who", "whom", "where", "when",
    "are", "were", "city", "cities", "country", "countries", "state", "states", "town", "towns",
    "place", "places", "nation", "nations", "element", "elements", "atomic", "has",
    "named", "there", "among",
    # Positional words: 'Count all non-empty Order ID rows below the header in the Customers sheet' asks a
    # plain COUNT, and a weak embedding match to some town once reported the spreadsheet words as dropped
    # filters, hijacking the count to clarify (2026-09-14). Numeric comparators ('below 100') were never
    # covered by this guard (content words are alphabetic), so exempting 'below'/'above' loses no real
    # constraint coverage.
    "below", "above", "current",
    # Comparatives are comparators too. Once the counted noun was read by its part of speech, 'more' in
    # "how many deliveries weigh more than 3 kg" surfaced as a place the query dropped (2026-10-01).
    "more", "less", "fewer", "greater", "higher", "lower", "larger", "smaller", "bigger",
    # Spreadsheet scope prose. These words do not identify a row filter or world entity; treating them as
    # unresolved predicates turned an exact COUNT(DISTINCT "order ID") into a clarification about an unrelated
    # numeric column in production.
    "across",
    # Presentation/provenance language describes how to display the answer, not an additional row predicate.
    # Schema-named columns still win via the sheet's own vocabulary.
    "calculation", "calculations", "step", "steps", "reasoning", "analysis", "breakdown",
})


# Words that ask for a share of a total. Only a division realizes one.
_SHARE_WORDS = SHARE_WORDS | {"percentages", "shares", "proportions", "fractions"}   # unstemmed words

# The world types a question can ask for by name, each with the singular a column or a world join shows.
_WORLD_TYPE_WORDS = {
    "country": "country", "countries": "country", "city": "city", "cities": "city",
    "continent": "continent", "continents": "continent", "state": "state", "states": "state",
}


# Payment and listing states. 'paid' and 'listed' are prose in "the total amount paid" and "payments are
# listed", and a row filter where the data records such a state; _uncovered decides which.
_STATUS_WORDS = frozenset({"paid", "listed"})


def _word_forms(word):
    forms = {word, word.rstrip("s"), word + "s"}
    if word.endswith("y"):
        forms.add(word[:-1] + "ies")                        # city -> cities
    if word.endswith("ies"):
        forms.add(word[:-3] + "y")
    return forms


def asked_world_types(question, sch, sql=""):
    """The world types ``question`` asks for by name ("which country", "by continent") that neither the uploaded
    tables' names nor ``sql`` provide: only a world join can bring one. "which country has the most deposits"
    ranked the banks, and "total amount by country" summed every restaurant into one total (Chrome exploration,
    2026-10-01). A type noun that only names the rows ("total amount for cities in France") is not asked for."""
    sch_words = _schema_vocabulary(sch)
    sqll = (sql or "").lower()
    return [word for word in _WORLD_TYPE_WORDS
            if re.search(r"\b(?:which|what|by|per|each)\s+" + word + r"\b", str(question or "").lower())
            and word not in sch_words and _WORLD_TYPE_WORDS[word] not in sch_words
            and _WORLD_TYPE_WORDS[word] not in sqll]


def _schema_vocabulary(sch):
    """The words the uploaded tables' own names and column names contribute, with plural forms and the
    comparable form the search reads them in (sql_schema.canon): a question's word is the schema's when it
    or its ``canon`` is in this set.

    Split on ANY non-alphanumeric: Sheets columns are space-named ('order ID'), and an underscore-only
    split left 'order' unrecognized ('Count ... Order ID rows' clarified with 'order' reported dropped
    even though the column is literally named that, 2026-09-14). A 'city' column also covers 'cities', and
    an 'Avg. monthly searches' column covers 'search' (customer report, 2026-10-02).
    """
    words = set()
    for column in sch:
        for name in (str(column["table"]).lower(), str(column["name"]).lower()):
            for part in {name} | set(re.split(r"[^a-z0-9]+", name)):
                if part:
                    words |= _word_forms(part) | {canon(part)}
    return words


def _residual_words(question, drop_surfaces):
    """Question words minus stopwords minus the surface tokens of any resolved world entity (those drive the
    structured filter)."""
    drop = set()
    for s in drop_surfaces:
        drop |= set(str(s).lower().split())
    words = "".join(ch.lower() if (ch.isalnum() or ch.isspace()) else " " for ch in question).split()
    return [w for w in words if w not in STOP and w not in drop]


def content_words(question, drop_surfaces=(), sch=(), closed=()):
    """The residual words that say something about the rows' content.

    Not a word that only names the tables, their columns or the spreadsheet: 'amount in France' is a column
    and a country, and the semantic path once ranked France's orders by similarity to the word 'amount',
    capped them at ten, and showed one opaque step instead of the lookup and filter (2026-09-27). Not a
    question or aggregate word (_QUERY_WORDS): 'highest' asks for a maximum. Not a closed-class word
    (``closed``, from engine.closed_class): 'everything in France' is a listing too.
    """
    other = _schema_vocabulary(sch) | _SPREADSHEET_WORDS | _QUERY_WORDS
    return [w for w in _residual_words(question, drop_surfaces) if w not in other and w not in closed]


def semantic_predicate(question, drop_surfaces=(), sch=(), closed=()):
    """The residual free-text predicate: 'who complained about bad delivery in France', France stripped ->
    drop who/about/in/complained (STOP) -> 'bad delivery'. Empty when the question asks for a computation
    (_OPERATOR_WORDS) or no residual word is content (``content_words``); otherwise the whole residual, so the
    embedding sees the question's phrase."""
    residual = _residual_words(question, drop_surfaces)
    if (EXCLUSION_CUES.search(question) or any(w in _OPERATOR_WORDS for w in residual)
            or not content_words(question, drop_surfaces, sch, closed)):
        return ""
    return " ".join(residual).strip()


SEARCH_MAX_CELLS = 1000                 # the distinct free-text cells a question-time search reads through the encoder


class KnowledgeQuery(EncoderQuery, KnowledgeBridgeMixin, KnowledgeTypingMixin, EntityQuery):
    """Live /api/knowledge served by the unified encoder: bge for connected entity resolution, the unified encoder
    for the anchored readout + operator + the unconnected free-text bridge. Persists the two bridge tables per
    user and answers the hybrid structured+semantic query; delegates aggregates / plain world joins to
    EntityQuery."""

    FREETEXT_MIN_AVGLEN = 12       # a non-connected text column is "free text" (embed it) if avg cell length > this
    HYBRID_LIMIT = 10

    _SHARE = ("alloc", "nc", "dims", "sid", "thr", "model", "nL", "tok", "qwen", "hdim")

    def __init__(self, deploy_dir=DATA_DIR):
        EntityQuery.__init__(self, deploy_dir)       # bge + Postgres + world metadata + spaCy
        load_encoder(self, deploy_dir)               # ONE MODEL: the trained encoder (operator+bridge+typing)
        # The planner composes a TableQuery (self.q11) for the single-table delegate path. Point it at the SAME
        # models (shared refs — one copy of each in memory) so EVERY path goes through the same weights.
        if getattr(self, "q11", None) is not None:
            for a in self._SHARE:
                setattr(self.q11, a, getattr(self, a))

    # ---------------- knowledgebase typing evidence + deterministic source grounding ----------------
    def route(self, table):
        """The table's routes, from its preparation (engine/prepared.py), and its typing evidence."""
        preparation = self._prepared(table)
        self._emit_typing(preparation.typing)
        return dict(preparation.routes)

    def _prepared(self, table):
        """The preparation of ``table`` (engine/prepared.py), its knowledgebase rows held by the request's database.
        A preparation computed in a conversation is kept for it."""
        database = current_database()
        if database is not None:
            held = database.prepared_for(table)
            if held is not None:
                return held
        from engine.deterministic.context import current_analysis_context
        context = current_analysis_context()
        preparation = preparations().get(self, table, context.conversation_id if context else None)
        if database is not None:
            database.add_preparation(preparation, table)
        return preparation

    def prepare_table(self, table):
        """What ``table`` needs from the knowledgebase, read once per version of the table (engine/prepared.py):

        * which knowledgebase table each column joins and the evidence (``_route_table``, engine/kb_columns.py);
        * every candidate entity of each distinct cell of a routed place column (``_city_matches``,
          ``_name_matches``), with each city's country and each canonical name's country and qid (``_bridge_rows``);
        * for a column joining a non-place table, the entity each of its cells names (``_resolve_world_qids``);
        * the knowledgebase rows those entities are, their labels, and the vectors of the city names the cells
          matched (a question's city words, ``_nn``).

        A composite column (engine/kb_columns.py ``read_split``) is an SQL row type. A cell is the entity its head field
        names, among those whose knowledgebase row names the entities its other fields name (``_references``, ``_keyed``:
        the knowledgebase's item-valued columns are its keys; 'Plymouth, Massachusetts' is the Plymouth whose row names
        Massachusetts). A cell whose head names no entity of the column's table joins it through a field of that table
        ('Adair County, Kentucky' joins the state table as Kentucky) and is itself no entity of it: each composite
        column keeps its cells' own entities apart (``identity``). A city column's cells are tied the same way to the
        entity another column of their row names, where the knowledgebase's keys hold between the two columns
        (``_row_context``), and so are a column's entities of any other type (a party beside its country). Matches are kept under the whole cell, as every reader of a preparation looks a cell up.
        Reads PostgreSQL and the models."""
        from engine.entities import city_of
        routes, typing, entity_tables, splits = self._route_table(table)
        qualified = self._qualifiers(splits)
        columns, cities, reached_cities, labels = {}, [], set(), set()
        order = sorted(routes.items(), key=lambda item: (WORLD_TABLE_TYPE.get(item[1]) == "city", item[0]))
        for (_name, column), world in order:
            world_type = WORLD_TABLE_TYPE.get(world)
            cells = self._cells(table, column)
            if not world_type or not cells:
                continue
            split = splits.get(column) or {}
            heads = split.get("heads", {})
            head = (lambda cell, heads=heads: heads.get(cell.strip(), cell.strip()))
            required = qualified.get(column, {})
            if world_type == "city":
                found, named = self._city_matches(sorted({head(cell) for cell in cells}))
                references = self._references("city", {c[0] for candidates in found.values() for c in candidates})
                matches = {}
                for cell in cells:
                    candidates = found.get(head(cell), [])
                    need = required.get(cell.strip())
                    if need:
                        kept = set(self._keyed([c[0] for c in candidates], need, references))
                        candidates = [c for c in candidates if c[0] in kept]
                    if candidates:
                        matches[cell] = candidates
                held = {"type": "city", "cells": matches}
                context = self._row_context(table, column, matches, references, columns)
                if context:
                    held["context"] = {key: context[key] for key in ("column", "share", "pairs")}
                    for cell, qid in context["picks"].items():
                        matches[cell] = [c for c in matches[cell] if c[0] == qid]
                    for cell in context["refuted"]:
                        matches.pop(cell, None)
                if split:
                    held["identity"] = {cell: (city_of(matches[cell]) if matches.get(cell) else None) for cell in cells}
                qids = sorted({candidate[0] for found_ in matches.values() for candidate in found_})
                held["countries"] = self._city_countries(qids)
                columns[column] = held
                reached_cities.update(qids)
                cities.extend(self._city_vectors(named))
            else:
                fields = {cell: [value for kind, value in quals if kind == world_type]
                          for cell, quals in split.get("qualifiers", {}).items()}
                own = self._name_matches(sorted({head(cell) for cell in cells}), world_type)
                through = self._name_matches(sorted({value for values in fields.values() for value in values}), world_type)
                matches, identity = {}, {}
                for cell in cells:
                    name = own.get(head(cell))
                    joined = name or next((through[value] for value in fields.get(cell.strip(), ()) if value in through), None)
                    if joined:
                        matches[cell] = joined
                    identity[cell] = name
                keys = sorted({matches.get(cell) or cell for cell in cells})
                columns[column] = {"type": world_type, "cells": matches, "names": self._canonical_names(world_type, keys),
                                   **({"identity": identity} if split else {})}
        nongeo, reached = {}, {}
        for col, label in sorted(entity_tables.items()):
            type_qid = self._type_qid(label)
            if not type_qid:
                continue
            split = splits.get(col) or {}
            heads = split.get("heads", {})
            cells = self._cells(table, col)
            found = self._world_candidates(sorted({heads.get(cell.strip(), cell.strip()) for cell in cells}), label)
            references = self._references(label[:63], {qid for qids in found.values() for qid in qids})
            candidates = {}
            for cell in cells:
                options = found.get(heads.get(cell.strip(), cell.strip()), [])
                need = qualified.get(col, {}).get(cell.strip())
                if need:
                    options = self._keyed(options, need, references)
                if options:
                    candidates[cell] = [[qid] for qid in options]
            context = self._row_context(table, col, candidates, references, columns, pick=lambda options: options[0][0])
            picks, refuted = (context["picks"], set(context["refuted"])) if context else ({}, set())
            matches = {cell: picks.get(cell) or (candidates[cell][0][0] if cell in candidates and cell not in refuted else None)
                       for cell in cells}
            nongeo[col] = {"label": label, "qid": type_qid, "matches": matches,
                           **({"context": {key: context[key] for key in ("column", "share", "pairs")}} if context else {})}
            entities = sorted({qid for qid in matches.values() if qid})
            labels.update(entities)
            block = self._reached_rows(label[:63], entities)
            if block:
                reached[label[:63]] = block
        for table_name in ("city", "Cities"):
            block = self._reached_rows(table_name, sorted(reached_cities))
            if block:
                reached[table_name] = block
        labels.update(reached_cities)
        return {"routes": [[name, column, world] for (name, column), world in sorted(routes.items())],
                "typing": typing, "columns": columns, "nongeo": nongeo,
                "reached": reached, "labels": read_labels(sorted(labels)), "cities": cities}

    def _references(self, table, qids):
        """{qid: the entities its row of knowledgebase.<table> names}: every value of the row that is an entity's qid,
        the row's own aside. The knowledgebase stores each item-valued property of an entity as the related entity's qid
        (db/sync/sync_entity.py, db/sync/build_qid_world.py): its keys are known from its rows, no column is named here.
        Read at preparation."""
        if not qids:
            return {}
        cursor = self._rconn().cursor()
        cursor.execute("SELECT to_regclass(%s)", (f'knowledgebase.{qident(table)}',))
        if cursor.fetchone()[0] is None:
            return {}
        cursor.execute(f"SELECT * FROM knowledgebase.{qident(table)} WHERE qid = ANY(%s)", (sorted(qids),))  # nosec B608: a quoted table name
        names = [description[0] for description in cursor.description]
        out = {}
        for row in cursor.fetchall():
            record = dict(zip(names, row))
            out[str(record["qid"])] = {str(value) for name, value in record.items()
                                       if name != "qid" and value is not None and _QID.fullmatch(str(value))}
        return out

    def _qualifiers(self, splits):
        """{column: {cell: {(kind, qid), ...}}}: the entities each composite cell's other fields name, each field read in the
        knowledgebase type its column's split named for it (engine/kb_columns.py ``read_split``): a country or state by
        its canonical name's qid, a city by ``city_of``, any other type by its word's entity."""
        from engine.entities import city_of
        wanted = {}
        for split in splits.values():
            for quals in split.get("qualifiers", {}).values():
                for kind, value in quals:
                    wanted.setdefault(kind, set()).add(value)
        resolved = {}
        for kind, values in sorted(wanted.items()):
            values = sorted(values)
            if kind in ("country", "state"):
                names = self._name_matches(values, kind)
                rows = self._canonical_names(kind, sorted(set(names.values())))
                resolved.update({(kind, value): rows.get(name, {}).get("qid") for value, name in names.items()})
            elif kind == "city":
                found, _named = self._city_matches(values)
                resolved.update({(kind, value): city_of(candidates) for value, candidates in found.items() if candidates})
            else:
                resolved.update({(kind, value): qid for value, qid in self._resolve_world_qids(values, kind).items()})
        return {column: {cell: {(kind, resolved[(kind, value)]) for kind, value in quals if resolved.get((kind, value))}
                         for cell, quals in split.get("qualifiers", {}).items()}
                for column, split in splits.items()}

    def _keyed(self, candidates, need, references):
        """Of ``candidates`` (qids, in order), those whose knowledgebase row names every entity ``need`` asks for
        ({(kind, qid)}: a composite cell's other fields); else those whose row names no entity of a kind ``need`` asks
        for, which the knowledgebase's keys neither confirm nor refute (a city whose region is not yet held); never one
        whose row names another entity of that kind. Read at preparation."""
        confirmed = [qid for qid in candidates if all(other in references.get(qid, set()) for _kind, other in need)]
        if confirmed:
            return confirmed
        kinds = {kind for kind, _other in need}
        return [qid for qid in candidates if not any(references.get(qid, set()) & self._kind_qids(kind) for kind in kinds)]

    def _kind_qids(self, kind):
        """The qids of every entity of knowledgebase type ``kind`` (its words), kept for the instance."""
        held = self.__dict__.setdefault("_kinds", {})
        if kind not in held:
            held[kind] = {row[0] for row in self._kb_rows(
                'SELECT DISTINCT qid FROM knowledgebase."words" WHERE type = %s AND qid IS NOT NULL', (kind,))}
        return held[kind]

    def _row_context(self, table, column, matches, references, places, pick=None):
        """The columns of ``table`` whose cells name, row by row, an entity the knowledgebase's row of the entity each
        ``column`` cell names also names (a city's country or region, a party's country): keys between the columns.
        ``matches``: {cell: its candidates, each [qid, ...]}; ``pick``: the choice among candidates (a city's
        ``city_of``, else the first). A routed country or state column is a key when, over the rows whose own cell
        names an entity, CELL_SHARE or more have a candidate whose row names it (SPLIT_LEAST such rows at least), and
        so do CELL_SHARE of those whose cell has a single candidate, where SPLIT_LEAST rows have one.

        Every key narrows a cell's candidates in its row: each keeps those ``_keyed`` keeps for the row's entity
        (confirmed, else neither confirmed nor refuted), the finest first, and ``pick`` chooses among those left. The
        join pins each (cell, its row's cell in the finest key) to the pick in most of that pair's rows; the finest key
        is the one naming the most entities, as a column of states names at least as many as the column of the
        countries they lie in ('Springfield' beside 'Massachusetts' and 'United States', SemTab table G04AXW0O, is
        narrowed by both and pinned on the state: the country alone, which agrees on every row, kept Springfield,
        Missouri). Each cell takes its pick in the most of its rows, and a cell with candidates that no row leaves one
        is ``refuted``. {"column": the finest key, "share": its agreement, "pairs": [[cell, its cell, qid], ...],
        "picks": {cell: qid}, "refuted": [cell, ...]}, or None. Read at preparation."""
        from collections import Counter

        from engine.entities import city_of
        from engine.kb_columns import CELL_SHARE, SPLIT_LEAST
        pick = pick or city_of
        at = table["columns"].index(column)
        keys = []
        for other, held in sorted(places.items()):
            if held.get("type") not in ("country", "state") or other == column:
                continue
            index = table["columns"].index(other)

            def entity(cell, held=held):
                name = held["cells"].get(cell)
                return (held["names"].get(name) or {}).get("qid") if name else None
            rows = [(str(row[at]), str(row[index])) for row in table["rows"]
                    if at < len(row) and index < len(row) and row[at] not in (None, "") and row[index] not in (None, "")]
            checked = agreed = single = single_agreed = 0
            for cell, ctx in rows:
                qid, candidates = entity(ctx), matches.get(cell) or []
                if not qid or not candidates:
                    continue
                checked += 1
                agreed += any(qid in references.get(c[0], set()) for c in candidates)
                if len(candidates) == 1:
                    single += 1
                    single_agreed += qid in references.get(candidates[0][0], set())
            if checked < SPLIT_LEAST or agreed / checked < CELL_SHARE:
                continue
            if single >= SPLIT_LEAST and single_agreed / single < CELL_SHARE:
                continue
            named = len({entity(ctx) for _cell, ctx in rows} - {None})
            keys.append(((named, agreed / checked, -index), other, index, entity, held["type"]))
        if not keys:
            return None
        keys.sort(key=lambda key: key[0], reverse=True)
        (_named, share, _index), other, pinned = keys[0][0], keys[0][1], keys[0][2]

        def cell_of(row, index):
            return str(row[index]) if index < len(row) and row[index] not in (None, "") else None
        narrowed, votes, pair_votes, held = {}, {}, {}, set()
        for row in table["rows"]:
            cell, ctx = cell_of(row, at), cell_of(row, pinned)
            candidates = (matches.get(cell) or []) if cell is not None else []
            if ctx is None or not candidates:
                continue
            held.add(cell)
            context = tuple(cell_of(row, index) for _score, _other, index, _entity, _kind in keys)
            if (cell, context) not in narrowed:
                options = candidates
                for (_score, _other, _index, entity, kind), value in zip(keys, context):
                    qid = entity(value) if value is not None else None
                    if qid:
                        kept = set(self._keyed([c[0] for c in options], {(kind, qid)}, references))
                        options = [c for c in options if c[0] in kept]
                narrowed[(cell, context)] = pick(options) if options else None
            chosen = narrowed[(cell, context)]
            if chosen:
                votes.setdefault(cell, Counter())[chosen] += 1
                pair_votes.setdefault((cell, ctx), Counter())[chosen] += 1
        picks = {cell: min(counted, key=lambda qid: (-counted[qid], qid)) for cell, counted in votes.items()}
        pairs = {pair: min(counted, key=lambda qid: (-counted[qid], qid)) for pair, counted in pair_votes.items()}
        refuted = sorted(held - set(picks))
        return {"column": other, "share": round(share, 4), "refuted": refuted,
                "pairs": [[cell, ctx, qid] for (cell, ctx), qid in sorted(pairs.items())], "picks": picks}

    def _route_table(self, table):
        """Which knowledgebase table each column of ``table`` joins (engine/kb_columns.py): (the place routes,
        {(table, column): world table}; the typing evidence, a record a column; the non-place joins, {column: the
        knowledgebase type}; each composite column's row type, {column: ``read_split``}). Read at preparation.

        A column of three or more cells that is no surrogate key (engine/kb_columns.py ``key_role``) and whose distinct
        cells are CELL_SHARE or more TEXT (``names_entities``) is read by the typed column head, which lists the tables
        it may join, the likeliest first (``KbColumns.candidates``): the table of the most specific fired type that has
        one; then the tables of the types under a fired type, by their own sigmoid but whatever it is; then those of
        the other fired types. A column it lists no table for but leans to (``KbColumns.leans``) is asked of the
        Decisions API, the head's fallback (``decide_types``, every column so asked in one call), and is listed the
        table of the type the API names when the head leans to that type; its typing record is named by "decisions".
        A column the head neither lists nor leans on joins nothing, and no model is asked. A composite
        column it lists a table for is read as an SQL row type by the first (``read_split``); one it lists none for is
        not split, its fields qualifying no entity (a hospital report's 66 columns were split for the 7 a table names,
        2026-12-02). The column joins the first listed table of which CELL_SHARE of its distinct cells have a word
        (engine/kb_columns.py ``shares``): a composite cell by its field of that table where it has one, else by its
        head field. A table under a fired type is so joined on its cells alone, the head's check being the fired type
        over it: a misspelled or headerless column of cities fires administrative territorial entity and scores city
        near zero, and trying such a table only at its own sigmoid's half lost SemTab's served cells 351,554 -> 347,932
        right (spider/results/RESULTS.md, 2026-12-05), while a column of counties is joined to cities the same way. A
        synthesized measure-currency column holds an ISO code the engine wrote, never an entity."""
        from engine.kb_columns import (CELL_SHARE, decide_types, join_columns, kb_columns, key_role, names_entities, read_split,
                                       sql_type_shares)
        columns, typing, keys = [], [], []
        for ci, col in enumerate(table["columns"]):
            if is_synthetic_currency_column(col):
                continue
            cells = [str(rw[ci]).strip() for rw in table["rows"] if ci < len(rw) and rw[ci] not in (None, "")]
            cells = [cell for cell in cells if cell]
            if len(cells) < 3 or sql_type_shares(cells)["TEXT"] == 0:
                continue
            if key_role(cells):
                keys.append(col)
            elif names_entities(cells):
                columns.append((col, cells))
        reader = kb_columns()
        with request_timing.span("typing"):
            named = reader.candidates(columns)
            unlisted = [i for i, found in enumerate(named) if not found]
            leaning = {i: lean for i, lean in zip(unlisted, reader.leans([columns[i] for i in unlisted]) if unlisted else ())
                       if lean}
        by_api = set()
        if leaning:
            with request_timing.span("kb_type_decisions"):
                answered = decide_types(table["name"], [columns[i] for i in sorted(leaning)], sorted(reader.table_of))
            for i, kind in zip(sorted(leaning), answered):
                if kind in leaning[i]:
                    named[i] = [(reader.table_of[kind], leaning[i][kind])]
                    by_api.add(i)
        decided = {i: found for i, found in enumerate(named) if found}
        splits = {}
        with request_timing.span("typing"):
            for i in sorted(decided):
                col, cells = columns[i]
                split = read_split(reader, col, cells, decided[i][0][0])
                if split:
                    splits[col] = split
        routes, entity_tables = {}, {}
        with request_timing.span("membership"):
            fields = {i: splits[columns[i][0]] for i in decided if columns[i][0] in splits}
            for i, (found, score, share) in sorted(join_columns(reader, columns, decided, fields).items()):
                col, _cells = columns[i]
                split = splits.get(col) or {}
                joined = share >= CELL_SHARE
                friendly = TYPE_TO_FRIENDLY.get(found)
                if joined and friendly is not None:
                    if friendly in self.words:
                        routes[(table["name"], col)] = friendly
                elif joined:
                    entity_tables[col] = found
                typing.append({"table": table["name"], "column": col, "kind": "knowledgebase_table",
                               "named_by": "decisions" if i in by_api else "head",
                               "table_named": found, "score": None if score is None else round(score, 4),
                               "cell_share": round(share, 4), "joined": joined,
                               "grounded_to": friendly if joined and friendly else found if joined else None,
                               **_row_type(split)})
            for col in keys:
                typing.append({"table": table["name"], "column": col, "kind": "knowledgebase_table", "named_by": None,
                               "table_named": None, "score": None, "cell_share": 0.0, "joined": False,
                               "grounded_to": None, "key": "PRIMARY KEY"})
        return routes, typing, entity_tables, splits

    def _type_qid(self, label):
        """The Wikidata qid of a knowledgebase type, by its label (knowledgebase."types")."""
        rows = self._kb_rows('SELECT qid FROM knowledgebase."types" WHERE label=%s LIMIT 1', (label,))
        return rows[0][0] if rows else None

    def _city_countries(self, qids):
        """Each city's country name: its first name row's that has one. Read at preparation."""
        countries = {}
        if qids:
            cursor = self._rconn().cursor()
            cursor.execute('SELECT qid, canon_country FROM knowledgebase."words" '
                           "WHERE type='city' AND qid = ANY(%s) ORDER BY qid, id", (qids,))
            for qid, country in cursor.fetchall():
                if country and not countries.get(qid):
                    countries[qid] = country
        return countries

    def _canonical_names(self, world_type, keys):
        """Each key's country and qid, as a bridge row holds them (``_bridge_rows``): the country of the key's
        canonical name, else the name itself, and for a country no row names the key itself; the qid the name
        names, the lowest of its qids (so an aggregate cannot fan out by the name's altLabels). Read at
        preparation."""
        cursor = self._rconn().cursor()
        countries, qids = {}, {}
        if keys:
            cursor.execute('SELECT canonical, canon_country FROM knowledgebase."words" '
                           "WHERE type=%s AND canonical = ANY(%s) ORDER BY canonical, id", (world_type, keys))
            for canonical, country in cursor.fetchall():
                if canonical not in countries or (country and countries[canonical] == canonical):
                    countries[canonical] = country or canonical
            cursor.execute('SELECT DISTINCT ON (lower(canonical)) lower(canonical), qid '
                           'FROM knowledgebase."words" WHERE type=%s AND lower(canonical) = ANY(%s) '
                           'AND qid IS NOT NULL ORDER BY lower(canonical), qid',
                           (world_type, [key.lower() for key in keys]))
            qids = dict(cursor.fetchall())
        return {key: {"country": countries.get(key, key if world_type == "country" else None),
                      "qid": qids.get(key.lower())} for key in keys}

    def _city_vectors(self, named):
        """(norm, qid, vector) of each city name the cells matched and each city it names (``_city_matches``): the
        name's bge-small vector (engine/embeddings.py Embedder), encoded here. It is the vector knowledgebase."words"
        stores for the name (db/sync/build_words.py), which this read from PostgreSQL until 2026-11-30: a cold read of
        up to 94 s for a 455-town column on production's knowledgebase. Read at preparation; reads no database."""
        surfaces = sorted(named)
        if not surfaces:
            return []
        vectors = Embedder.get().encode(surfaces)
        return [[normalize_surface(surface), qid, encode_city_vector(vector)]
                for surface, vector in zip(surfaces, vectors) for qid in named[surface]]

    def _reached_rows(self, table, qids):
        """{"columns", "rows"} of the knowledgebase table's rows with ``qids``. Read at preparation."""
        if not qids:
            return None
        cursor = decimal_cursor(self._rconn())
        cursor.execute("SELECT to_regclass(%s)", (f'knowledgebase.{qident(table)}',))
        if cursor.fetchone()[0] is None:
            return None
        cursor.execute(f"SELECT * FROM knowledgebase.{qident(table)} WHERE qid = ANY(%s) ORDER BY qid", (qids,))
        return {"columns": [description[0] for description in cursor.description],
                "rows": [[stored_value(value) for value in row] for row in cursor.fetchall()]}

    # ---------------- NON-GEO world join over pre-synchronized facts ----------------
    # The faithful Wikidata tables (knowledgebase."hospital"/"software"/...) join like the geo ones: resolve the uploaded
    # cell -> the type's qid (knowledgebase.words, type=<leaf>), JOIN knowledgebase."<leaf>" ON qid, filter by a world attribute
    # (country), aggregate the uploaded metric. Missing facts abstain; serving never fetches or writes them.
    def _world_candidates(self, values, label):
        """value -> every entity of type ``label`` the value's word names, in the order a name two entities share picks
        among them (``_resolve_world_qids``): {value: [qid, ...]}, empty for a value with no word. Read at preparation."""
        from engine.kb_columns import kb_columns
        reader = kb_columns()
        matched = reader.match(list(values), label)
        out = {value: [] for value in values}
        surfaces = sorted({surface for surface, _sim in matched.values()})
        if not surfaces:
            return out
        cursor = self._rconn().cursor()
        cursor.execute(f'SELECT surface, qid FROM knowledgebase."words" WHERE type=%s '  # nosec B608: a constant order
                       f'AND norm = ANY(%s) AND surface = ANY(%s) AND qid IS NOT NULL '
                       f'ORDER BY surface, canonical = surface DESC, {_ENTITY_TIE_BREAK}',
                       (label, reader.norms(label, surfaces), surfaces))
        candidates = {}
        for surface, qid in cursor.fetchall():
            if qid not in candidates.setdefault(surface, []):
                candidates[surface].append(qid)
        for value, (surface, _sim) in matched.items():
            if value in out:
                out[value] = list(candidates.get(surface, []))
        return out

    def _resolve_world_qids(self, values, label, required=None):
        """value -> the world qid of type ``label`` (None when none): the entity of the value's word of that type
        (engine/kb_columns.py ``match``: its nearest by meaning, else the Decisions API's choice among its nearest),
        so a name in another language, script or spelling names it. knowledgebase.words.type stores the exact
        Wikidata label ('academic journal'). The word is read back by its own surface; a name two entities share
        picks one the same way every time: the entity whose own name it is (its canonical name), then the primary
        entity of the name, then the lowest numeric QID (2026-10-02: 87 hospital names named two QIDs, and either could
        be served). ``required`` ({value: {(kind, qid), ...}}): a value whose other fields name entities takes the first
        of its word's entities ``_keyed`` keeps. Every distinct value at once, at preparation."""
        found = self._world_candidates(values, label)
        required = {value: need for value, need in (required or {}).items() if need}
        references = self._references(label[:63], {qid for value in required for qid in found.get(value, ())}) if required else {}
        out = {}
        for value in values:
            options = found.get(value, [])
            if value in required:
                options = self._keyed(options, required[value], references)
            out[value] = options[0] if options else None
        return out

    def _world_type_map(self):
        """{snake(leaf label) -> type qid} for the mirrored non-geo tables, from taxonomy.csv. Cached."""
        m = getattr(self, "_wtmap", None)
        if m is None:
            import csv as _csv
            from engine.taxonomy import snake
            m = {}
            try:
                for r in _csv.DictReader(open(DATA_DIR / "taxonomy.csv", encoding="utf-8")):
                    if r.get("status") in ("accepted", "added"):
                        cats = [r[f"category_{i}"] for i in range(1, 10) if r.get(f"category_{i}")]
                        if cats:
                            m[snake(cats[-1])] = r["qid"]
            except Exception:                                            # noqa: BLE001
                pass
            self._wtmap = m
        return m

    def _nongeo_plan(self, norm, question, sch):
        """Plan a non-geo world join from calibrated evidence and exact source keys.

        An entity's world facts answer three requests: its country or its country's continent as a
        filter ("total deposits for banks in Switzerland", "total deposits for banks in Europe"), its
        country as the dimension of a grouped or ranked total ("total deposits by country", "which country
        has the most deposits"), and the uploaded rows ranked inside such a filter ("which bank has the
        most deposits in Europe"). The actual fine type is established by a majority of exact
        ``knowledgebase.words`` matches. A sheet with a
        place column answers places through that column, so there the question must also name the type
        ("for hospitals in France"): a person-name column, which grounds as some entity type, cannot hijack
        the place aggregate. Thus model abstention cannot remove deterministic coverage, and model output
        cannot invent a join.
        """
        import re as _re
        from engine.knowledge_tables import ARGMAX_CUES, ARGMIN_CUES, _world_word_is_output
        from engine.tables import name_words
        agg = self.read_op_all(question, sch)
        if agg is None or (agg[2] is not None and agg[1] not in {t["name"] for t in norm}):
            return None
        ql = question.lower()
        country = self._resolve(question, "country")
        continent = None if country else self._resolve(question, "continent")
        # The entity's country is the answer's dimension when the question asks for countries and the upload
        # holds no country column of its own (which would answer it as own data).
        word = next((w for w in ("countries", "country") if _re.search(r"\b" + w + r"\b", ql)), None)
        by_country = (bool(word)
                      and not any(part in ("country", "countries") for c in sch for part in name_words(c["name"]))
                      and _world_word_is_output(question, word, agg))
        if not (country or continent or by_country):
            return None
        cues = set(_re.findall(r"[a-z]+", ql))
        order = (("ASC" if cues & ARGMIN_CUES else "DESC")
                 if cues & (ARGMAX_CUES | ARGMIN_CUES) else None)
        own_dimension = None
        if not by_country and agg[0] in ("SUM", "AVG") and agg[2] is not None:
            own_dimension = self._own_dimension(question, sch, agg[1])
        aggregate = agg
        if (by_country and agg[0] == "COUNT" and order is None
                and _re.search(r"\b(?:by|per|each)\s+countr", ql)):
            aggregate = None                                  # "how many banks per country": rows per value
        places = None
        for t in norm:
            preparation = self._prepared(t)
            for col in t["columns"]:
                found = preparation.nongeo.get(col)                       # FINE type = dominant knowledgebase.words type
                if not found:                                             # the cells resolve to (prepared)
                    continue
                wl, tqid = found["label"], found["qid"]
                # English plural forms count as naming the type: hospital->hospitals (-s), university->universities
                # (-y/-ies), church->churches (-es); a bare "s?" missed every -ies plural and silently dropped the
                # university family to the clarify path.
                def _names_type(w):
                    stem = _re.escape(w[:-1]) + r"(?:y|ies)" if w.endswith("y") else _re.escape(w) + r"(?:s|es)?"
                    return _re.search(r"\b" + stem + r"\b", ql)
                if not any(_names_type(w) for w in wl.replace("_", " ").split() if len(w) > 3):
                    if places is None:                           # the tables' place routes, read once
                        places = any(WORLD_TABLE_TYPE.get(world) in PLACE_TYPES
                                     for table in norm
                                     for _t, _c, world in self._prepared(table).record.get("routes", ()))
                    if places:
                        continue
                if not any(name == "country" for name, _type in self._database().catalog(wl[:63])):
                    continue                                             # need knowledgebase."<wl>".country
                if aggregate is not None and aggregate[2] is not None and aggregate[1] != t["name"]:
                    continue                                             # the measure lives on another sheet
                return {"table": t, "col": col, "label": wl, "qid": tqid,
                        "country": country[0] if country else None,
                        "continent": continent[0] if continent else None,
                        "aggregate": aggregate, "by_country": by_country,
                        "own_dimension": own_dimension, "order": order}
        return None

    def _nongeo_matches(self, table, column):
        """{cell: qid or None} for a column joining a non-place knowledgebase table, as its preparation resolved
        every distinct cell (``_resolve_world_qids``); the knowledgebase rows they reach join the request's
        database."""
        preparation = self._prepared(table)
        found = preparation.nongeo[column]
        return dict(found["matches"])

    def _serve_world_type(self, norm, question, sch, plan, schema):
        """Aggregate an uploaded NON-GEO table joined to its faithful Wikidata world table.
        e.g. hospitals.csv(hospital, beds) + 'total beds for hospitals in United States' -> resolve each hospital to
        a pre-synchronized knowledgebase."hospital" row, keep those whose .country = 'United States', SUM(beds).
        A continent filter walks one hop further, to knowledgebase.country.continent; the entity's country
        groups or ranks the total; an uploaded column ranks it inside the filter.

        The per-cell entity resolution is the engine's resolver (Python); it persists the connected bridge,
        and the shared deterministic plan runs every relational step after it in both programs, returning the
        derivation trail (docs/SHEETS_AS_REASONING.md): lookup -> filtered -> total."""
        t = plan["table"]; label = plan["label"]
        ci = t["columns"].index(plan["col"])
        aggregate = plan["aggregate"]

        matches = self._nongeo_matches(t, plan["col"])
        resolved = []                                                     # (upload row, resolved world qid)
        named, matched = [], []                                           # the rows that name an entity; which resolved
        for rw in t["rows"]:
            v = str(rw[ci]) if ci < len(rw) and rw[ci] not in (None, "") else None
            if not v:
                continue
            wq = matches.get(v)
            named.append(rw)
            matched.append(bool(wq))
            if wq:
                resolved.append((list(rw), wq))

        wl = label[:63]                                                   # table = the EXACT Wikidata label
        joins = [{"left_table": t["name"], "left_col": plan["col"], "right_table": wl, "right_col": "qid"}]
        required = {wl: {"country"}}
        meaning_filter = None
        if plan["country"]:
            meaning_filter = {"filter_table": wl, "attr": "country", "value": plan["country"]}
        elif plan["continent"]:
            joins.append({"left_table": wl, "left_col": "country", "right_table": "country", "right_col": "qid"})
            required["country"] = {"continent"}
            meaning_filter = {"filter_table": "country", "attr": "continent", "value": plan["continent"]}
        if plan["by_country"]:
            dimension, order = (wl, "country"), plan["order"]
        elif plan["own_dimension"]:
            dimension, order = plan["own_dimension"][:2], plan["own_dimension"][2]
        else:
            dimension, order = None, None
        # A value the upload holds is the user's filter ('total deposits for UBS in Europe').
        own_filters = [(table, column, value) for table, column, value in self._own_value_matches(question, norm)
                       if table == t["name"]]
        # A row whose entity matched no knowledgebase entity cannot be counted. The answer says how many and
        # names them; when they are most of the rows it could count it declines (DECISIONS.md, 2026-10-02).
        # A US hospital the lookup missed used to lower "total transfers to US hospitals" without a word.
        unmatched = unmatched_rows(t, plan["col"], named, matched, own_filters, label)
        declined = unmatched_clarification(question, unmatched, label)
        if declined:
            return declined
        model = f'engine - non-geo world join (pre-synchronized knowledgebase."{wl}")'
        from engine.deterministic.context import current_analysis_context, current_execution_record
        context = current_analysis_context()
        if context is None:                                   # production enters one per request (engine/server.py)
            raise RuntimeError("world questions are served inside an analysis context")
        from engine.deterministic.world import lower_world_query, reference_schema
        from engine.numeric import wire_rows
        from engine.sql_ast import Aggregate, Star
        from engine.sql_schema import SchemaGraph
        self._persist_connected(t, plan["col"], label, [(str(row[ci]), qid) for row, qid in resolved])
        self._connect({table["name"]: table for table in norm}, sch)
        shared_plan = lower_world_query(
            slug=context.slug, schema=sch, uploaded=[t["name"]], foreign_keys=[],
            joins=joins, mapping=self._mapping(t["name"], plan["col"]), route_table=t["name"],
            meaning_filter=meaning_filter, own_filters=own_filters,
            world_rate=None, as_of=None, aggregate=aggregate, calculation=None, conversion=None,
            reference_columns=reference_schema(self._database(), required), dimension=dimension, order=order)
        columns, rows = self.q11._execute_deterministic({t["name"]: t}, shared_plan, self._world_version(),
                                                        labels=self._qid_labels)
        record = current_execution_record()
        response = {"question": question, "as_of": None, "sql": record["final_sql"],
                    "result": {"columns": columns, "rows": wire_rows(rows)},
                    "views": record["views"], "deterministic": record, "model": model}
        if unmatched:
            response["unmatched"] = unmatched
            response["warnings"] = [
                f"{unmatched['rows']} of the {unmatched['of']} rows name a {label} that could not be matched to a "
                f"known {label} ({unmatched_names(unmatched)}); they are not counted."]
        # The computation, with the grain it is computed per (the entity's country, or the uploaded column
        # a ranking keeps), for the registered calculation checks.
        graph = SchemaGraph.from_planner(sch, [])
        expression = None
        if aggregate is not None:
            operand = Star() if aggregate[2] is None else self._schema_column(graph, aggregate[1], aggregate[2])
            expression = Aggregate(aggregate[0], operand)
        return self._record_computation(response, question, norm, graph, expression, own_filters, [],
                                        tuple(dimension) if dimension else None)

    # ---------------- connected / unconnected split ----------------
    def _avglen(self, table, col):
        ci = table["columns"].index(col)
        vals = [str(r[ci]) for r in table["rows"] if r[ci] is not None and str(r[ci]).strip()]
        return (sum(len(v) for v in vals) / len(vals)) if vals else 0.0

    def _freetext_cols(self, table, connected):
        """non-connected, non-numeric columns whose cells are sentence-like (avg length > FREETEXT_MIN_AVGLEN):
        remarks/notes/comments — NOT short enums (status/tier) or names."""
        out = []
        for ci, c in enumerate(table["columns"]):
            if c in connected:
                continue
            vals = [r[ci] for r in table["rows"] if r[ci] is not None and str(r[ci]).strip()]
            if not vals or all(_is_num(v) for v in vals):
                continue
            if self._avglen(table, c) > self.FREETEXT_MIN_AVGLEN:
                out.append(c)
        return out

    def _table_plan(self, table):
        """Return {table, conn:[(col,wtype)], unconn:[col], freetext:col} for a table that has BOTH a connected
        column and a free-text column (the hybrid-eligible shape), else None."""
        routes = self.route(table)                                  # {(tname,col): friendly world table}
        conn = [(c, WORLD_TABLE_TYPE.get(routes[(table["name"], c)]))
                for c in table["columns"] if (table["name"], c) in routes]
        unconn = self._freetext_cols(table, {c for c, _ in conn})
        if not unconn:
            return None
        return {"table": table, "conn": conn, "unconn": unconn,
                "freetext": max(unconn, key=lambda c: self._avglen(table, c))}

    @staticmethod
    def _searchable(plan):
        """Whether a search can read this table's free-text columns within a request: it reads each distinct cell
        through the encoder, about 70 ms each on a CPU, and "sales from short term customers, under 3 months" spent
        14 minutes on 11,500 cells of a column that was only long, before any reader saw it (2026-10-30)."""
        table = plan["table"]
        indexes = [table["columns"].index(column) for column in plan["unconn"]]
        distinct = {str(row[index]) for row in table["rows"] for index in indexes if index < len(row)}
        return len(distinct) <= SEARCH_MAX_CELLS

    # ---------------- clarify: detect a query that dropped part of the question + propose a rephrasing ----------------
    def _word_qid(self, w):
        """the world qid a single content word resolves to (exact normalized match in knowledgebase.\"words\" across the geo
        entity types), so _uncovered can tell a word is COVERED when its QID appears in the qid-keyed knowledgebase SQL."""
        try:
            norm = normalize_surface(w)
            types = self._names_by_type({norm}).get(norm, {})
            qids = sorted(qid for type_ in ("country", "continent", "city", "state") for qid in types.get(type_, ()))
            return qids[0] if qids else None
        except Exception:                                        # noqa: BLE001
            return None

    def _uncovered(self, question, sch, sql):
        """Content words whose meaning did NOT reach the SQL — the query silently dropped part of the question.
        Two failure modes this catches (not just the bare SELECT * one):
          - 'German sales' -> SELECT * : Germany never gets filtered, 'sales' never aggregated (BOTH dropped).
          - 'French sales' -> SELECT name WHERE France : France IS filtered, but 'sales' (a measure) produced no
            aggregate -> 'sales' is dropped. (Not degenerate, so the old gate missed it.)
        A word is COVERED if it resolves to an entity that appears in the SQL, or is a measure word AND the SQL
        aggregates. Returns the dropped words; empty = the query faithfully reflects the question."""
        import re as _re
        sqll = (sql or "").lower()
        has_agg = bool(_re.search(r'\b(sum|count|avg|min|max)\s*\(', sqll))
        sch_words = _schema_vocabulary(sch)
        CUE = set(_QUERY_WORDS | _SPREADSHEET_WORDS)       # realized by the operator, never a filter (see _QUERY_WORDS)
        if _re.search(r'\breturn\s+(?:the|a|an|this|that)\b', question.lower()):
            CUE.add("return")
        if _re.search(r'\bcount\s*\(\s*distinct\b', sqll):
            # These words are realized by COUNT(DISTINCT ...), even though they do not occur
            # literally in the emitted SQL. A column actually named "value" is already covered by
            # sch_words, so this only closes the operator-language false-positive.
            CUE |= {"distinct", "unique", "different", "value", "values"}
        # A world type the question asks for ("which country", "by country") is realized only by a column of that
        # name or by a world join that brings one (asked_world_types).
        asked = asked_world_types(question, sch, sql)
        # Closed-class words carry grammar, not a constraint: 'everything in France' drops nothing. Negation and
        # exclusion cues are never closed-class here (engine.closed_class), so a dropped 'not' is still caught.
        closed = closed_class_words(question)
        literals = {word for c in sch for value in (c.get('values') or ())
                    if value is not None for word in lexical_words(value)}
        # A finite verb or an adverb says what the rows did or how, never which rows. Each was declined as a
        # dropped town: "which item sold the most units" (sold), "how many documents are still pending"
        # (still), "how many deliveries weigh more than 3 kg" (weigh), "how many leads came from France"
        # (came) (Chrome exploration, 2026-10-01). A word the data holds as a value ("Sold") is still a row
        # filter, and so are the payment and listing states that the prose rule below decides.
        action = {w for w in action_words(question) if w not in literals and w not in _STATUS_WORDS}
        content = [w for w in lexical_words(question)
                   if w not in STOP and w not in CUE and len(w) > 1 and w not in closed
                   and w not in action and w not in sch_words and canon(w) not in sch_words]
        # A weak embedding match to a town must not reinterpret ordinary query
        # prose as geography. Only exempt bounded grammatical forms, and never
        # when a status column or an observed literal makes the word a real
        # business constraint. Invoices/orders are not evidence of payment.
        state_columns = any(
            set(_re.findall(r"[a-z]+", str(c['name']).lower())) &
            {'status', 'state', 'paid', 'listed', 'settled'} for c in sch
        )
        if has_agg and not state_columns and set(content) & _STATUS_WORDS:
            prose = set()
            if _re.search(r'\b(?:is|are|was|were)\s+listed\b', question, _re.I):
                prose.add('listed')
            payment_fact = any(
                set(_re.findall(r'[a-z]+', str(c['table']).lower())) & {'payment', 'payments'}
                for c in sch
            )
            if payment_fact and _re.search(r'\bamount\s+paid\b', question, _re.I):
                prose.add('paid')
            if literals & {'unpaid', 'unlisted', 'pending', 'settled', 'refunded'}:
                prose.clear()
            content = [word for word in content if word not in prose or word in literals]
        # Target words are covered only when SQL uses the exact direct-rate column for that
        # target. Unrelated arithmetic or a rate for another currency cannot bypass clarify.
        currency_target = currency_conversion_target(question)
        if (currency_target is not None and has_agg and "*" in sqll
                and currency_rate_attribute(currency_target) in sqll):
            realized = currency_conversion_words(currency_target)
            content = [word for word in content if word not in realized]
        if content:
            # A month the query compares a date column with is realized: "how many transfers were signed
            # in August" (engine/sql_dates.py).
            from engine.sql_dates import realized_month_words
            from engine.sql_durations import realized_duration_words
            # So is a duration the query compares a span by: "users who stayed for more than 6 months".
            realized = realized_month_words(question, sql or "") | realized_duration_words(question, sql or "")
            content = [word for word in content if word not in realized]
        if content and _re.search(r'\bcount\s*\(', sqll):
            # The noun a count cue governs is what COUNT counts: the head of the words after 'how many' /
            # 'number of', up to the first grammar word. 'how many leads from Europe' was declined because
            # 'leads' sat 0.85 from the city of Leeds; in 'how many German leads' 'German' is still checked.
            # The head is the run's last noun, so 'how many leads came from France' counts leads, not 'came'.
            # A ranking by the count reads the same way: "which country has the most leads" ranks by COUNT(*) and
            # was declined over 'leads' (Chrome exploration, 2026-10-01).
            cues = COUNT_CUE + (r"|most|fewest|least" if _re.search(r'\border\s+by\s+count\s*\(', sqll) else "")
            low = question.lower()
            nouns = noun_words(question)
            for cue in _re.finditer(r"\b(?:" + cues + r")\s+", low):
                run = []
                for token in _re.findall(r"[a-z]+|[.,;:!?]", low[cue.end():]):
                    if token in closed or not token.isalpha() or len(run) == 4:
                        break                                # a noun phrase ends at grammar or punctuation
                    run.append(token)
                if run:
                    heads = [token for token in run if token in nouns]
                    head = heads[-1] if heads else run[-1]
                    content = [word for word in content if word != head]
        if content and has_agg:
            # A quantity noun after a word of the tables' names is that measure's amount: "the total search
            # volume" sums "Avg. monthly searches" and was declined over 'volume' (customer report,
            # 2026-10-02). After any other word ("shipping volume") it is still checked.
            spoken = _re.findall(r"[a-z]+", question.lower())
            quantities = {after for before, after in zip(spoken, spoken[1:]) if after in QUANTITY_WORDS
                          and (before in sch_words or canon(before) in sch_words)}
            content = [word for word in content if word not in quantities]
        if content and has_agg:
            # The same holds for the rows another aggregate is taken over: "the average score of the leads"
            # was declined over 'leads' (Chrome exploration, 2026-10-01). A word before them ('German leads')
            # is still checked.
            rows = measured_rows(question, frozenset(sch_words))
            # A participle on the measured column says how its values came about: "the total quantity
            # purchased" (2026-10-01). The payment and listing states stay with the prose rule.
            described = measure_participles(question, frozenset(sch_words)) - _STATUS_WORDS
            content = [word for word in content if word not in rows and word not in described]
        if content and _re.search(r'\border\s+by\b|[<>]', sqll):
            # A graded adjective is realized by the ordering or the comparison: "what was the most expensive
            # event" was declined over 'expensive' (Chrome exploration, 2026-10-01).
            graded = degree_words(question)
            content = [word for word in content if word not in graded]
        if content:
            # A place is ONE name however many words it has, and its demonym is that name plus '-n'/'-an'
            # ('European' Europe, 'North American' North America). When a span names a qid the query filters
            # on, its words are covered. Word by word, 'united' in 'the United Kingdom' surfaced another country,
            # 'north' surfaced a town called North, and 'European' surfaced Germany: each declined a correct
            # plan (2026-09-30).
            words = list(lexical_words(question))
            spans = {" ".join(words[i:i + n]): words[i:i + n]
                     for n in (3, 2, 1) for i in range(len(words) - n + 1)}
            forms = {phrase: {phrase, *demonym_stems(phrase)} for phrase in spans}
            qids = self._phrase_qids({form for group in forms.values() for form in group})
            covered = {word for phrase, group in forms.items()
                       if any(qid.lower() in sqll for form in group for qid in qids.get(form, ()))
                       for word in spans[phrase]}
            content = [word for word in content if word not in covered]
        # A share is realized only by a division: "what percentage of orders are from Paris" listed the Paris
        # customers (Chrome exploration, 2026-10-02).
        asked += [word for word in content if word in _SHARE_WORDS and not _re.search(r"/|\bdiv", sqll)]
        content = [word for word in content if word not in _SHARE_WORDS]
        if not content:
            return asked
        nonid = [c for c in sch if c.get("affinity") in ("INTEGER", "REAL") and not is_surrogate_key(c["name"])
                 and c.get("qvec") is not None]
        uv = self._encode(content) if nonid else None

        def measure(i):
            return bool(nonid) and max(_cos(uv[i], np.asarray(c["qvec"], np.float32)) for c in nonid) > 0.5

        dropped = []
        for i, w in enumerate(content):
            if _re.search(r"\b" + _re.escape(w) + r"\b", sqll):  # the word literally appears in the SQL (a filter value
                continue                                         # like continent='Asia') -> it WAS used; covered. This
            wq = self._word_qid(w)                               # qid-keyed SQL: a word is COVERED if its resolved QID
            if wq and wq.lower() in sqll:                        # appears (knowledgebase filters on qids, e.g. continent='Q46')
                continue
            if has_agg and w not in literals and w not in _STATUS_WORDS and measure(i):
                # A measure word the aggregate realizes, as the docstring says; the town check below used to
                # come first, and "which category brought in the most revenue" was declined (2026-10-01).
                continue
            if wq:
                # A place named exactly that the query never filtered on. The fuzzy check below knows only
                # countries and cities, so "which bank has the most deposits in Europe" ranked every bank in the
                # world (Chrome exploration, 2026-10-01).
                dropped.append(w)
                continue
            ent = self._best_world_entity([w])                   # also catches continents/currencies _best_world_entity
            #                                                      doesn't resolve (it only knows country/city).
            if ent:
                if ent[1].lower() not in sqll:               # resolved to an entity the query did NOT filter on
                    dropped.append(w)
                continue                                     # entity present in the SQL -> used
            if not has_agg and measure(i):                   # a measure word, but no aggregate applied -> dropped
                dropped.append(w)
            elif not w.isascii():
                # Unsupported-language wording cannot disappear because the world
                # resolver happens not to recognize it. Normalize or clarify it.
                dropped.append(w)
        return asked + dropped

    def _phrase_qids(self, phrases):
        """The place qids each phrase names exactly (the resolver's exact-name lookup), in one lookup."""
        norms = {}
        for phrase in phrases:
            norm = normalize_surface(phrase)
            if norm:
                norms.setdefault(norm, []).append(phrase)
        try:
            by_type = self._names_by_type(set(norms))
        except Exception:                                        # noqa: BLE001 — same contract as _word_qid
            return {}
        found = {}
        for norm, types in by_type.items():
            qids = {qid for type_, group in types.items() if type_ in PLACE_TYPES for qid in group}
            for phrase in norms.get(norm, ()) if qids else ():
                found.setdefault(phrase, set()).update(qids)
        return found

    def _best_world_entity(self, tokens, floor=0.6):
        """Best (token, canonical, type, sim) world-entity guess across tokens, even BELOW the 0.80 resolve
        threshold, so 'German' surfaces Germany (~0.7) for the rephrase. PREFERS country over city — a demonym
        like 'German'/'French' means the country, not some town literally named 'German'.

        Cities are searched only when no token is near a country, the one case their guess is returned. The city
        search is an approximate scan of 213k vectors, 0.5 to 0.9 s each on the production database, and it ran
        for every token beside the country one (2026-10-27: 124 of 243 questions spent a median 0.77 s on it,
        mostly in the data-signal pre-gate)."""
        vectors = []
        for w in tokens:
            try:
                vectors.append((w, Embedder.get().encode([w])[0]))
            except Exception:                                # noqa: BLE001
                continue
        best_country = None
        for w, vec in vectors:
            cc, cs = self._nn(vec, "country")
            if cc and cs >= floor and (best_country is None or cs > best_country[3]):
                best_country = (w, cc, "country", float(cs))
        if best_country:
            return best_country
        best_city = None
        for w, vec in vectors:
            ci, ci_s = self._nn(vec, "city")
            if ci and ci_s >= floor and (best_city is None or ci_s > best_city[3]):
                best_city = (w, ci, "city", float(ci_s))
        return best_city

    def _clarify(self, question, norm, fks, sch):
        """A best-guess UNAMBIGUOUS rephrasing + the bindings, from the model's SUB-THRESHOLD signals — so the user
        confirms an interpretation instead of getting a degenerate query. Returns {proposed, bindings} or None when
        there is no usable guess (a genuine 'list all customers' stays a plain SELECT *)."""
        import re as _re
        # tokens that name a table or column are SCHEMA, not world entities — exclude them so 'customers' isn't
        # bge-matched to some town (which would wrongly clarify a plain 'list all customers').
        sch_words = _schema_vocabulary(sch)
        content = [w for w in _re.findall(r"[a-z]+", question.lower())
                   if w not in STOP and len(w) > 1 and w not in sch_words and canon(w) not in sch_words]
        if not content:
            return None
        ent = self._best_world_entity(content)               # ('german','Germany','country',0.70) | None
        if ent and _re.fullmatch(r"[Qq]\d+", str(ent[1] or "")):
            ent = None                                       # words row whose canonical is a raw Wikidata QID (data
        ent_tok = ent[0] if ent else None                    # gap): never surface a QID in a human-facing rephrase
        _, scores = self.read_op_model(norm, question, fks)
        sum_s, avg_s, cnt_s = scores.get("SUM", 0.0), scores.get("AVG", 0.0), scores.get("COUNT", 0.0)
        nonid = [c for c in sch if c.get("affinity") in ("INTEGER", "REAL") and not is_surrogate_key(c["name"])]
        qv = self._encode([question])[0]
        measure = max(nonid, key=lambda c: _cos(qv, c["qvec"])) if nonid else None
        mword, mscore = None, 0.0
        cand = [w for w in content if w != ent_tok]
        if measure is not None and cand:
            mv = self._encode(cand); mvec = np.asarray(measure["qvec"], np.float32)
            mword, mscore = max(((w, _cos(mv[i], mvec)) for i, w in enumerate(cand)), key=lambda z: z[1])
        table = norm[0]["name"]
        bindings, op_word, measure_part = [], None, None
        if measure is not None and (mscore > 0.45 or sum_s > 0.4 or avg_s > 0.4):
            op_word = "average" if (avg_s > sum_s and avg_s > 0.4) else "total"
            measure_part = measure["name"]
            bindings.append({"token": mword or measure["name"], "kind": "measure", "target": measure["name"],
                             "op": "AVG" if op_word == "average" else "SUM",
                             "score": round(float(max(mscore, sum_s, avg_s)), 2)})
        elif cnt_s > 0.5:
            op_word = "count"
        if ent:
            bindings.append({"token": ent[0], "kind": ent[2], "target": ent[1], "score": round(ent[3], 2)})
        if ent is None and measure_part is None and op_word != "count":
            return None                                      # nothing usable to propose
        where = f" in {ent[1]}" if ent else ""
        if op_word == "count":
            proposed = f"how many {table}{where}"
        elif measure_part:
            proposed = f"{op_word} {measure_part}{where}"
        elif ent:
            proposed = f"{table}{where}"                     # just the world filter (e.g. 'customers in Germany')
        else:
            return None
        return {"proposed": proposed.strip(), "bindings": bindings}

    def _country_name_for_qid(self, qid):
        """A resolved country comes back as a QID (knowledgebase.words stores qids), but the connected bridge's `country`
        column holds the canonical country NAME (canon_country). Map qid -> name so the hybrid filter and the city
        context-disambiguation compare name-vs-name. Returns None if the qid isn't a known country."""
        import re
        if not qid:
            return None
        if not re.match(r"^Q\d+$", str(qid)):
            return qid                                                # already a name (defensive) -> pass through
        return self._qid_labels([qid]).get(qid)

    @staticmethod
    def _compiled_column(norm, name):
        """Whether the sheet compiler names a column of the request's workbook ``name`` (engine/prepared.py
        prepared_workbook: compiled once per content). True where the workbook cannot be compiled: the planner's own
        names are then all there is."""
        from engine.prepared import prepared_workbook
        from engine.program.semantics import fold
        try:
            _key, prepared = prepared_workbook(norm)
        except Exception as error:                       # noqa: BLE001 - the planner's names stand
            print(f"workbook not compiled for a column's name: {type(error).__name__}", flush=True)
            return True
        return any(fold(column.name) == fold(name) for table in prepared.catalog.tables for column in table.columns)

    @staticmethod
    def _compiled_numbers(norm, name):
        """Whether every column of the request's workbook the sheet compiler names ``name`` is a column of numbers, its
        cells that are no number set apart by kind (engine/sheet/compiler.py _type_column). False where it names none,
        or the workbook cannot be compiled."""
        from engine.prepared import prepared_workbook
        from engine.program.semantics import fold
        from engine.sheet.names import V_NUMBER
        try:
            _key, prepared = prepared_workbook(norm)
        except Exception as error:                       # noqa: BLE001 - the refusal stands
            print(f"workbook not compiled for a column's type: {type(error).__name__}", flush=True)
            return False
        kinds = [column.kind for table in prepared.catalog.tables for column in table.columns if fold(column.name) == fold(name)]
        return bool(kinds) and all(kind == V_NUMBER for kind in kinds)

    @classmethod
    def _measure_refusal(cls, norm, question, graph, reader_only):
        """The refusal of a total or average whose named column holds cells that are no number
        (query_contract.unreadable_measure_violation), or None where it is not made."""
        unreadable = unreadable_measure_violation(question, graph)
        if not unreadable:
            return None
        operand = unreadable_operand(question, graph)[0]
        if not cls._compiled_column(norm, operand):
            # The name is the sheet's title, which the request's first line holds over its real header: no column,
            # and the cells under it are the sheet's labels. "Which state had the highest monthly average number of
            # total TANF recipient families" was refused naming the 59 states under "TANF: Total Number of Families"
            # as values that are no numbers (fresh dev as served, 2026-11-28).
            return None
        if reader_only and not figured_cells(graph, operand) and cls._compiled_numbers(norm, operand):
            # The reader decided the question (engine.routing.reader_decides) over the sheet compiler's column, a column
            # of numbers whose cells that say a value is withheld or missing ("(D)", "Suppressed", "N/A", "-": no digit)
            # stand apart from its numbers: no world route reads the measure, and a total of the numbers leaves no
            # amount out. A cell that holds a figure ("118 (accounting says 11800)") still refuses, and so does every
            # such cell where the world routes would read the measure. Government sheets hold such cells by the
            # thousand (fresh dev's 172 workbooks: 37,047 in their columns of numbers), and the never-read set's read
            # of 2026-12-10 asked 23 of 1,774 questions back with this refusal (which cells, its wall does not say).
            return None
        return unreadable

    def serve(self, tables, question, as_of=None, schema=None, explicit_fks=(), dataset_semantics=(),
              reader_only=False):
        """Hybrid structured+semantic retrieval when the question has a free-text predicate AND the data has a
        free-text column AND it is not an aggregate AND it filters by a place of the world that the sheet's cells
        connect to ("who ordered a trench coat in France": the world filter is the search's point); otherwise delegate to EntityQuery
        (which uses the unified operator via read_op_all). Any hybrid error falls back to EntityQuery so the world path
        never hard-fails. ``reader_only``: the reader decided the question (engine.routing.reader_decides), or a world
        route already failed it (engine/knowledge.py), so no world route here or below is consulted. The search stands in
        for no undecided answer: one the own-data path holds very likely wrong is served with that mark and owed its
        retry (engine/retry.py), where until 2026-11-28 the search took it and returned rows by similarity with no
        mark, or an error (5 of the first 80 WikiTableQuestions dev questions as served, none right)."""
        norm, fks = self.ingest(tables, explicit_fks=explicit_fks)
        sch, _, _ = self.schema(norm, fks)
        # A total or average of a column the question names whose cells are not all numbers is refused naming the
        # cells (query_contract.unreadable_operand), before any route reads it. Both world routes read their
        # measure with read_op_all, which counted the rows when the named column was text ("total amount in France"
        # was 5 orders) and totaled a saved reference's `estimated amount` beside it (2026-10-09).
        graph = SchemaGraph.from_planner(sch, fks)
        unreadable = self._measure_refusal(norm, question, graph, reader_only)
        if unreadable:
            return {"question": question, "as_of": as_of, "clarify": True, "reason": unreadable,
                    "result": None, "error": None, "model": UNREADABLE_MEASURE_MODEL}
        # A question the reader decided reads no world route: the search below is never consulted, so neither the
        # question's operator (read_op_all, the unified encoder over its phrases: about 0.5 s of a warm turn on an
        # instance) nor its country, words or own values are read for it.
        if not reader_only:
            is_agg = self.read_op_all(question, sch) is not None
            if is_agg and schema:                                        # NON-GEO world join over synchronized facts
                ngp = None
                try:
                    ngp = self._nongeo_plan(norm, question, sch)
                    if ngp:
                        return verify_nonempty(
                            self._serve_world_type(norm, question, sch, ngp, schema), question)
                except Exception as e:                                    # noqa: BLE001 — fall through to the geo/delegate path
                    if ngp is not None:
                        return {"question": question, "error": f"{type(e).__name__}: {e}", "result": None}
                    print(f"[knowledge_query] non-geo serving failed: {type(e).__name__}", flush=True)
            cr = None if is_agg else self._resolve(question, "country")   # (country QID, sim, surface) | None — resolved ONCE
            closed = frozenset() if is_agg else closed_class_words(question)
            # A quoted cell value ('GOLD customers', 'in Paris') is an exact filter, never words to search for.
            own = [] if is_agg else self._own_value_matches(question, norm)
            drop = ([cr[2]] if cr else []) + [value for _table, _column, value in own]
            pred = "" if is_agg else semantic_predicate(question, drop, sch, closed)
            plan = next((p for p in (self._table_plan(t) for t in norm) if p), None) if pred else None
            # Only where the question filters by a place of the world (``cr``): a value the upload's own cells hold
            # ("who ordered a trench coat in Paris", "previous to Tom Andrews who was elected?") is the reader's to read,
            # and with no decided reading its answer is marked very likely wrong and retried. The search took such a
            # question whenever a column of the sheet connected to the world, and answered with no mark (2 of the first
            # 40 WikiTableQuestions dev questions as served, 2026-11-28, neither right).
            if plan and not (self._searchable(plan) and plan["conn"] and cr):
                plan = None
            # The search reads one sheet; a filter on another sheet needs the structured path's joins.
            if plan and any(table != plan["table"]["name"] for table, _column, _value in own):
                plan = None
            if plan and pred and schema:
                try:
                    # _resolve returns a country QID, but the connected bridge stores + filters/disambiguates on the
                    # country NAME (canon_country). Map qid -> canonical name here; otherwise "in France" compares
                    # 'Q142' against 'France' and the EXISTS matches nothing (silent empty result).
                    cname = self._country_name_for_qid(cr[0]) if cr else None
                    if cr and not cname:
                        cname = cr[2]                                      # last resort: the surface the user typed
                    mention = tuple((w, tuple(sorted(_word_forms(w))))
                                    for w in content_words(question, drop, sch, closed))
                    return self._serve_hybrid(norm, fks, sch, question, pred, plan,
                                              cname, as_of, schema, mention,
                                              [(column, value) for _table, column, value in own])
                except Exception as e:                                   # noqa: BLE001 — never hard-fail the world path
                    print(f"hybrid serve failed, delegating: {type(e).__name__}", flush=True)
        # Delegate the aggregate / plain-world-join path to EntityQuery EXPLICITLY (not super()): in this MRO
        # TableQuery precedes EntityQuery (EncoderQuery pulls TableQuery in early), so super().serve would hit the
        # 2-arg TableQuery.serve. EntityQuery.serve's own super() is relative to EntityQuery and correctly chains
        # RoutedQuery->PgQuery->KnowledgeTableQuery (skipping TableQuery). read_op_all inside that chain still resolves
        # to EncoderQuery's metric-space operator via MRO.
        res = verify_nonempty(
            EntityQuery.serve(self, tables, question, as_of=as_of, schema=schema,
                              explicit_fks=explicit_fks, dataset_semantics=dataset_semantics,
                              reader_only=reader_only), question)
        if isinstance(res, dict) and res.get("decomposition_required"):
            return {
                "question": question,
                "as_of": as_of,
                "clarify": True,
                "decomposition_required": res["decomposition_required"],
                "model": "engine - typed AST decomposition requested",
            }
        if isinstance(res, dict) and (res.get("clarify") or res.get("error")):
            # Neither has a query whose wording the coverage gate below could check. Read against no SQL, every
            # word of "keyword volume for home inspection checklist" was dropped, and the planner's error became a
            # clarification asking "Which interpretation should I use?" with nothing to choose (2026-10-05).
            return res
        calculations = tuple((res or {}).get("calculations") or ()) if isinstance(res, dict) else ()
        if calculations and any(row.get("status") != "satisfied" for row in calculations):
            return calculation_clarify(question, res, calculations)
        currency = (res or {}).get("currency") if isinstance(res, dict) else None
        # Clarify gate (COVERAGE): if the query silently DROPPED part of the question — a degenerate SELECT *
        # ('German sales'), OR a measure word with no aggregate ('French sales' -> SELECT name WHERE France) — offer
        # a best-guess unambiguous rephrasing (from the model's sub-threshold signals) for the user to confirm,
        # instead of "bullshitting" a wrong query. The clarify UI lets the user confirm or edit before re-running.
        typed_coverage = (res or {}).get('coverage') if isinstance(res, dict) else None
        # The own-data planner has already certified its complete typed AST. Do
        # not reinterpret a proven exclusive date boundary through SQL token
        # matching ("after August 10" legitimately emits an August 11 boundary).
        # World/composed routes without that proof still use their residual gate.
        certified = isinstance(typed_coverage, dict) and typed_coverage.get('complete') is True
        if schema and not certified:
            try:
                sql = _coverage_sql(res)
                dropped = list(dict.fromkeys(self._uncovered(question, sch, sql)))
                if currency and currency.get("status") == "satisfied":
                    realized = currency_conversion_words(currency["target"])
                    dropped = [word for word in dropped if word not in realized]
                claimed = _calculation_coverage_words(calculations)
                dropped = [word for word in dropped if word not in claimed]
            except Exception as e:                           # verification failures cannot certify an answer
                print(f"coverage check failed: {type(e).__name__}", flush=True)
                return {"question": question, "as_of": as_of, "clarify": True,
                        "proposed": "", "bindings": [], "dropped": [],
                        "error": "The interpretation could not be verified. Please retry.",
                        "model": "engine - interpretation verification unavailable"}
            if dropped:
                try:
                    c = self._clarify(question, norm, fks, sch)
                except Exception as e:                       # noqa: BLE001
                    print(f"clarify failed: {type(e).__name__}", flush=True); c = None
                # No rephrasing expresses a share: "what share of the total amount comes from Paris" was offered
                # "total unit price".
                rephrased = (bool(c) and c["proposed"].strip().lower() != (question or "").strip().lower()
                             and not set(dropped) & _SHARE_WORDS)
                # A world type or an exactly named place the query never realized is a dropped constraint whether
                # or not a rephrasing exists: "which country has the most deposits" served the top bank because
                # none was found (Chrome exploration, 2026-10-01).
                firm = [word for word in dropped
                        if word in _WORLD_TYPE_WORDS or word in _SHARE_WORDS or not word.isascii() or self._word_qid(word)]
                if rephrased or firm:
                    return {"question": question, "as_of": as_of, "clarify": True,
                            "original_sql": (res or {}).get("sql"),
                            "proposed": c["proposed"] if rephrased else "",
                            "bindings": c["bindings"] if rephrased else [], "dropped": dropped,
                            "calculations": calculations,
                            "computation": (res or {}).get("computation"),
                            "currency": currency,
                            "model": DROPPED_PART_MODEL}
            if isinstance(res, dict):
                res['coverage'] = Coverage(not dropped, tuple(dropped)).record()
        return res


def _demo():
    if not os.environ.get("KB_PG_PASSWORD"):
        print("set KB_PG_PASSWORD to run the live world-DB demo"); return
    schema = os.environ.get("AUTH_TEST_SUB", "world_demo")
    Q = KnowledgeQuery()
    print(f"loaded KnowledgeQuery (hdim={Q.hdim}); schema={schema}\n")
    CUST = {"name": "customers", "columns": ["name", "city", "remarks"], "rows": [
        ["Ada", "Paris", "package arrived late and damaged, terrible delivery"],
        ["Lin", "Lyon", "great product, very happy with the quality"],
        ["Bo", "Berlin", "shipping was slow and the box was crushed"],
        ["Sam", "Nice", "excellent service, fast and smooth"],
        ["Mai", "Tokyo", "the courier lost my parcel, awful logistics"],
        ["Eve", "Munich", "love it, would buy again"]]}
    for q in ["who complained about bad delivery in France", "who complained about bad delivery",
              "how many customers in France"]:
        res = Q.serve([CUST], q, schema=schema)
        print(f"Q: {q}\n   model={res['model'].split(' - ')[0]}\n   sql={res.get('sql')}")
        rr = (res.get("result") or {}).get("rows") or []
        for row in rr[:5]:
            print("   ", row)
        print()


if __name__ == "__main__":
    _demo()
