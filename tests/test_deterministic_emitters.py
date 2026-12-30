"""Hermetic contract tests for the paired deterministic SQL/Python emitters."""

from __future__ import annotations

import statistics
import tempfile
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, event, text

from engine.deterministic import (
    AggregateValue,
    AnalysisPlan,
    AntiJoinView,
    BinaryValue,
    CalculatedView,
    ColumnSpec,
    ColumnValue,
    CombinedView,
    CrossView,
    DeterministicAnalysis,
    EnrichedView,
    Enrichment,
    ExecutionMode,
    FilteredView,
    LiteralValue,
    MergeKey,
    PlanSection,
    PredicateValue,
    ProjectedView,
    ReducedView,
    RelationshipSpec,
    SelectedValue,
    TableSpec,
    ViewValue,
    lower_select_query,
)
from engine.deterministic.context import (
    analysis_execution_context,
    current_execution_record,
    set_execution_record,
)
from engine.deterministic.emitter import PythonEmitter, SQLEmitter
from engine.sql_rank import PoolSelection
from engine.deterministic.plan import JunctionValue
from engine.prepared import RequestDatabase, register_functions
from engine.sql_ast import (
    Aggregate,
    BinaryExpr,
    ColumnRef,
    Comparison,
    Join,
    Literal,
    OrderTerm,
    SelectItem,
    SelectQuery,
    SQLType,
    Star,
)



def _sqlite_engine():
    """An in-memory SQLite engine with the functions every request database has (engine/prepared.py)."""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    event.listen(engine, "connect", lambda connection, _record: register_functions(connection))
    return engine

def _plan() -> AnalysisPlan:
    customers = TableSpec(
        name="customers",
        class_name="Customer",
        attribute="customers",
        schema="conversation",
        columns=(
            ColumnSpec(
                "customer_id",
                "customer_id",
                SQLType.INTEGER,
                primary_key=True,
                nullable=False,
            ),
            ColumnSpec("name", "name", SQLType.TEXT, nullable=False),
        ),
    )
    country = TableSpec(
        name="country",
        class_name="Country",
        attribute="country",
        schema="knowledgebase",
        columns=(
            ColumnSpec("qid", "qid", SQLType.TEXT, primary_key=True, nullable=False),
            ColumnSpec("name", "name", SQLType.TEXT, nullable=False),
        ),
    )
    city = TableSpec(
        name="city",
        class_name="City",
        attribute="city",
        schema="knowledgebase",
        columns=(
            ColumnSpec("qid", "qid", SQLType.TEXT, primary_key=True, nullable=False),
            ColumnSpec("name", "name", SQLType.TEXT, nullable=False),
            ColumnSpec("country", "country", SQLType.TEXT, nullable=False),
        ),
        relationships=(RelationshipSpec("country", "country", ("country",), ("qid",)),),
    )
    orders = TableSpec(
        name="orders",
        class_name="Order",
        attribute="orders",
        schema="conversation",
        columns=(
            ColumnSpec(
                "order_id",
                "order_id",
                SQLType.INTEGER,
                primary_key=True,
                nullable=False,
            ),
            ColumnSpec("customer_id", "customer_id", SQLType.INTEGER, nullable=False),
            ColumnSpec("amount", "amount", SQLType.REAL, nullable=False),
            ColumnSpec("city", "city", SQLType.TEXT, nullable=False),
        ),
        relationships=(
            RelationshipSpec(
                "customer_id", "customers", ("customer_id",), ("customer_id",)
            ),
            RelationshipSpec("city", "city", ("city",), ("qid",)),
        ),
    )
    return AnalysisPlan(
        slug="total_amount",
        tables=(orders, customers, city, country),
        views=(
            CombinedView("total_amount_combined", ("orders", "customers")),
            EnrichedView(
                "total_amount_enriched",
                "total_amount_combined",
                (
                    Enrichment("city", "orders", ("city",)),
                    Enrichment("country", "orders", ("city", "country")),
                ),
            ),
            FilteredView(
                "total_amount_filtered",
                "total_amount_enriched",
                PredicateValue(
                    ColumnValue("country", "name"), "=", LiteralValue("France")
                ),
            ),
            CalculatedView(
                "total_amount_calculated",
                "total_amount_filtered",
                (
                    SelectedValue(
                        "gross_amount",
                        BinaryValue(
                            ColumnValue("orders", "amount"),
                            "*",
                            LiteralValue(Decimal(2)),
                        ),
                    ),
                ),
            ),
            ReducedView(
                "total_amount_total",
                "total_amount_calculated",
                (AggregateValue("total_amount", "SUM", ViewValue("gross_amount")),),
            ),
        ),
    )


def test_python_source_is_readable_object_graph_and_feed_forward_pipeline():
    generated = PythonEmitter().emit(
        _plan(), dataset_version="d1", knowledgebase_release="kb1"
    )
    assert generated.entrypoint == "orders_customers.py"
    assert set(generated.files) == {
        "base.py",
        "orders.py",
        "customers.py",
        "city.py",
        "country.py",
        "orders_customers.py",
    }
    orders = generated.files["orders.py"]
    assert "_customer_id_value: Mapped[int]" in orders
    assert "customer_id: Mapped['Customer'] = relationship(" in orders
    assert "city: Mapped['City'] = relationship(" in orders
    wrapper = generated.files["orders_customers.py"]
    assert "class OrdersCustomers:" in wrapper
    assert "def total_amount(self) -> AnalysisResult:" in wrapper
    assert (
        "from engine.deterministic.operators import EQ, MULTIPLY, SUM, View" in wrapper
    )
    assert "total_amount_enriched = total_amount_combined.for_each(" in wrapper
    assert "selectinload(Order.city).selectinload(City.country)" in wrapper
    assert "selectinload(Order.customer_id)" not in wrapper
    assert "set_committed_value(orders, 'customer_id', customers)" in wrapper
    assert 'lazy="raise"' in orders
    assert "total_amount_filtered = total_amount_enriched.filter(" in wrapper
    assert "total_amount_calculated = total_amount_filtered.for_each(" in wrapper
    assert "total_amount_total = total_amount_calculated.reduce(" in wrapper
    assert "SUM(result.total_amount, row.gross_amount)" in wrapper


def test_both_emitters_are_byte_deterministic_and_have_matching_stages():
    plan = _plan()
    first_python = PythonEmitter().emit(plan)
    second_python = PythonEmitter().emit(plan)
    first_sql = SQLEmitter().emit(plan)
    second_sql = SQLEmitter().emit(plan)
    assert first_python.files == second_python.files
    assert first_python.source_sha256 == second_python.source_sha256
    assert first_sql.source == second_sql.source
    assert first_sql.source_sha256 == second_sql.source_sha256
    assert [statement.split('"', 2)[1] for statement in first_sql.statements] == [
        view.name for view in plan.views
    ]
    assert 'FROM "total_amount_combined"' in first_sql.statements[1]
    assert 'FROM "total_amount_enriched"' in first_sql.statements[2]
    assert 'FROM "total_amount_filtered"' in first_sql.statements[3]
    assert 'FROM "total_amount_calculated"' in first_sql.statements[4]


def test_generated_python_and_sql_execute_to_the_same_result():
    from engine.deterministic.runtime import execute_python

    engine = _sqlite_engine()
    with engine.connect() as connection:
        connection.execute(text("ATTACH DATABASE ':memory:' AS conversation"))
        connection.execute(text("ATTACH DATABASE ':memory:' AS knowledgebase"))
        connection.execute(
            text(
                "CREATE TABLE conversation.customers (customer_id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE conversation.orders ("
                "order_id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, amount NUMERIC NOT NULL, city TEXT NOT NULL)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE knowledgebase.country (qid TEXT PRIMARY KEY, name TEXT NOT NULL)"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE knowledgebase.city (qid TEXT PRIMARY KEY, name TEXT NOT NULL, country TEXT NOT NULL)"
            )
        )
        connection.execute(
            text("INSERT INTO conversation.customers VALUES (1, 'Ada'), (2, 'Lin')")
        )
        connection.execute(
            text(
                "INSERT INTO knowledgebase.country VALUES ('Q142', 'France'), ('Q30', 'United States')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO knowledgebase.city VALUES "
                "('Q90', 'Paris', 'Q142'), ('Q60', 'New York City', 'Q30')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO conversation.orders VALUES "
                "(10, 1, 12.50, 'Q90'), (11, 1, 7.50, 'Q90'), (12, 2, 100, 'Q60')"
            )
        )
        analysis = DeterministicAnalysis(_plan(), conversation_schema="conversation")
        generated = analysis.emit().python
        orm_statements = []

        def capture_orm_statement(_conn, _cursor, statement, _params, _ctx, _many):
            orm_statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture_orm_statement)
        python_result = execute_python(
            generated,
            connection,
            schema_map={"conversation": "conversation"},
            row_limit=10_000,
        )
        event.remove(engine, "before_cursor_execute", capture_orm_statement)
        first_order = python_result.views[0].rows[0].orders
        assert first_order.customer_id.name == "Ada"
        assert len(
            [sql for sql in orm_statements if sql.lstrip().upper().startswith("SELECT")]
        ) == 3

        orm_statements.clear()
        event.listen(engine, "before_cursor_execute", capture_orm_statement)
        python_only = analysis.run(
            connection, mode=ExecutionMode.PYTHON, estimated_rows=3
        )
        event.remove(engine, "before_cursor_execute", capture_orm_statement)
        transaction_statements = [
            sql.strip().upper()
            for sql in orm_statements
            if "SAVEPOINT" in sql.upper()
        ]
        assert sum(sql.startswith("SAVEPOINT") for sql in transaction_statements) == 1
        assert not any(
            sql.startswith("ROLLBACK TO SAVEPOINT")
            for sql in transaction_statements
        )
        assert python_only.rows == ({"total_amount": 40},)

        result = analysis.run(connection, mode=ExecutionMode.VERIFY, estimated_rows=3)
    assert result.rows == ({"total_amount": 40},)
    record = result.record()
    assert [view["op"] for view in record["views"]] == [
        "join",
        "world_join",
        "filter",
        "convert",
        "group_agg",
    ]
    assert [len(view["rows"]) for view in record["views"]] == [3, 3, 2, 2, 1]
    assert record["views"][-1]["columns"] == ["total_amount"]


def test_auto_policy_uses_python_only_below_the_configured_limit():
    from engine.deterministic.runtime import (
        choose_execution_mode,
        debug_generation_enabled,
    )

    assert (
        choose_execution_mode("auto", estimated_rows=10, python_row_limit=10)
        is ExecutionMode.PYTHON
    )
    assert (
        choose_execution_mode("auto", estimated_rows=11, python_row_limit=10)
        is ExecutionMode.SQL
    )
    assert choose_execution_mode("verify", estimated_rows=1) is ExecutionMode.VERIFY
    for kwargs in (
        {"estimated_rows": -1},
        {"estimated_rows": True},
        {"estimated_rows": 1, "python_row_limit": -1},
        {"estimated_rows": 1, "python_row_limit": False},
    ):
        try:
            choose_execution_mode("sql", **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid execution budget was accepted: {kwargs}")
    assert debug_generation_enabled("development")
    assert not debug_generation_enabled("production")
    assert debug_generation_enabled("production", explicit=True)


def test_auto_python_has_a_hard_materialized_row_limit_and_sql_fallback():
    from unittest.mock import patch

    table = TableSpec(
        "items",
        "Item",
        "items",
        "conversation",
        (ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),),
    )
    plan = AnalysisPlan(
        "items",
        (table,),
        (
            CombinedView("items_combined", ("items",)),
            ProjectedView(
                "items_result",
                "items_combined",
                (SelectedValue("id", ColumnValue("items", "id")),),
            ),
        ),
    )
    engine = _sqlite_engine()
    with engine.connect() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS conversation")
        connection.exec_driver_sql(
            "CREATE TABLE conversation.items (id INTEGER PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation.items VALUES (1), (2), (3)"
        )
        result = DeterministicAnalysis(
            plan, conversation_schema="conversation"
        ).run(
            connection,
            mode="auto",
            estimated_rows=2,
            python_row_limit=2,
        )
        assert result.mode is ExecutionMode.SQL
        assert result.rows == ({"id": 1}, {"id": 2}, {"id": 3})
        assert result.fallback_reason and "2-row limit" in result.fallback_reason

        from engine.deterministic.operators import PythonRowLimitExceeded

        try:
            DeterministicAnalysis(plan, conversation_schema="conversation").run(
                connection,
                mode="python",
                estimated_rows=2,
                python_row_limit=2,
            )
        except PythonRowLimitExceeded:
            pass
        else:
            raise AssertionError("explicit Python ignored its hard row limit")

        with patch(
            "engine.deterministic.service.execute_python",
            side_effect=RuntimeError("generated runtime failed"),
        ):
            recovered = DeterministicAnalysis(
                plan, conversation_schema="conversation"
            ).run(
                connection,
                mode="auto",
                estimated_rows=2,
                python_row_limit=3,
            )
        assert recovered.mode is ExecutionMode.SQL
        assert recovered.rows == ({"id": 1}, {"id": 2}, {"id": 3})
        assert recovered.fallback_reason == (
            "RuntimeError: generated runtime failed"
        )


def test_execution_source_rows_survive_duplicates_groups_fanout_and_join_multiplicity():
    from engine.deterministic.operators import SourceRowKey, View

    keys = [SourceRowKey("conversation", "t", ("rowid",), (i,)) for i in (1, 2, 3)]
    view = View("input", (("a", 10), ("a", 10), ("b", 5)), source_rows=tuple((k,) for k in keys))
    filtered = view.filter("only_a", lambda row: row[0] == "a")
    assert filtered.source_rows == ((keys[0],), (keys[1],))
    grouped = view.group_reduce("totals", lambda row: row[0], lambda _: 0, lambda total, row: total + row[1])
    assert grouped.rows == (20, 5) and grouped.source_rows == ((keys[0], keys[1]), (keys[2],))
    sorted_ = view.sort("top", keys=lambda row: (row[1],), descending=(True,), limit=1, ties_on=1)
    assert sorted_.source_rows == ((keys[0],), (keys[1],))
    fanout = filtered.for_each("copies", lambda row: [row, row])
    assert fanout.source_rows == ((keys[0],), (keys[0],), (keys[1],), (keys[1],))
    other = View("dimension", (1, 2), source_rows=((keys[2],), (keys[2],)))
    product = filtered.cross("joined", other, lambda left, right: left[1] * right)
    total = product.reduce("sum", 0, lambda current, value: current + value)
    assert total.rows == (60,)
    assert total.source_rows == ((keys[0], keys[2], keys[0], keys[2], keys[1], keys[2], keys[1], keys[2]),)
    assert View("unknown", (10,)).reduce("sum", 0, lambda total, value: total + value).source_rows == (None,)
    assert View("empty", ()).reduce("count", 0, lambda total, _: total + 1).source_rows == ((),)


def test_served_execution_source_keys_resolve_to_original_duplicate_sheet_rows():
    from engine.deterministic.context import analysis_execution_context, current_execution_record
    from engine.deterministic.lower import lower_select_query
    from engine.prepared import scratch_database
    from engine.provenance import ProvenanceContext
    from engine.sql_ast import Aggregate, ColumnRef, Comparison, Literal, SelectItem, SelectQuery, SQLType
    from engine.tables import TableQuery

    metadata = {"sourceSheet": "Sales", "sourceRange": "B5:C8",
                "columnBindings": [{"name": "city", "column": "B"}, {"name": "amount", "column": "C"}],
                "sourceRows": {"encoding": "ranges", "count": 3, "ranges": [[0, 6, 3]]}}
    table = {"name": "orders", "columns": ["city", "amount"],
             "rows": [["Paris", 10], ["Paris", 10], ["Berlin", 5]], "import": metadata}
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Paris", "Berlin"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [10, 10, 5]}]
    query = SelectQuery((SelectItem(Aggregate("SUM", ColumnRef("orders", "amount", SQLType.INTEGER)), "total"),), "orders",
                        where=Comparison(ColumnRef("orders", "city", SQLType.TEXT), "=", Literal("Paris")))
    plan = lower_select_query("paris_total", query, schema, [])
    context = ProvenanceContext([table], uploaded_count=1)
    with scratch_database() as database, analysis_execution_context(None, "source-trace", execution_mode="verify"):
        database.load({"orders": table}, schema)
        _, answer = TableQuery.__new__(TableQuery)._execute_deterministic({"orders": table}, plan)
        assert answer == [(20,)]
        record = current_execution_record()
        decorated = context.decorate_response({"computation": record})
    trace = decorated["computation"]["source_lineage"]
    assert trace["input_lineage_coverage"]["unknown_source_keys"] == 0
    assert trace["input_lineage_coverage"]["unknown_output_row_occurrences"] == 0
    final = trace["stages"][str(plan.output)]["rows"][0]
    keys = [trace["source_keys"][i] for i in final["source_keys"]]
    assert [key["key_values"] for key in keys] == [[1], [2]]
    lineage = context.input_lineage("orders")
    rows = [lineage.rows.index(("Paris", 10))]  # Equal values cannot identify both originals.
    assert rows == [0]
    contributors = lineage.resolve_row_keys([{k: key[k] for k in ("schema", "table", "key_columns", "key_values")} for key in keys],
                                             (1,), rowid_source_sha256=lineage.source_sha256)
    assert [cell["source_cell"]["address"] for cell in contributors["cell_lineage"]] == ["C6", "C7"]
    assert context.decorate_response(decorated)["computation"]["source_lineage"] == trace
    changed = {**table, "rows": [["Paris", 99], ["Paris", 10], ["Berlin", 5]]}
    refused = ProvenanceContext([changed], uploaded_count=1).execution_lineage(record["source_lineage"])
    assert refused["input_lineage_coverage"]["resolved_source_keys"] == 0
    assert refused["input_lineage_coverage"]["unknown_source_keys"] == 2


def test_distinct_projection_retains_all_duplicate_sources_before_order_and_limit():
    from engine.provenance import ProvenanceContext
    from engine.prepared import scratch_database
    from engine.tables import TableQuery
    from engine.deterministic.lower import UnsupportedDeterministicPlan

    table = {"name": "items", "columns": ["kind", "value"],
             "rows": [["red", 10], ["red", 10], [None, 5], [None, 5], ["red", 20]]}
    schema = [{"table": "items", "name": name, "affinity": kind, "values": [row[i] for row in table["rows"]]}
              for i, (name, kind) in enumerate((("kind", "TEXT"), ("value", "INTEGER")))]
    query = SelectQuery((SelectItem(ColumnRef("items", "kind", SQLType.TEXT)),
                         SelectItem(ColumnRef("items", "value", SQLType.INTEGER))), "items", distinct=True)
    context = ProvenanceContext([table], uploaded_count=1)
    for selected, expected in ((query, [("red", 10), (None, 5), ("red", 20)]),
                               (replace(query, order_by=(OrderTerm(query.select[1].expression, "ASC"),), limit=1), [(None, 5)])):
        plan = lower_select_query("kinds", selected, schema, [])
        with scratch_database(), analysis_execution_context(None, "distinct-test", execution_mode="verify"):
            planner = TableQuery()
            columns, rows = planner.execute({"items": table}, schema, "", query=selected, deterministic_plan=plan)
            assert set(rows) == set(expected) and len(rows) == len(expected)
            trace = context.execution_lineage(current_execution_record()["source_lineage"])
            assert trace["input_lineage_coverage"]["unknown_source_keys"] == 0
            final = trace["stages"][str(plan.output)]["rows"]
            assert sorted(len(row["source_keys"]) for row in final) == ([2] if selected.limit else [1, 2, 2])
    unsafe = replace(query, select=(query.select[0],), order_by=(OrderTerm(query.select[1].expression, "ASC"),))
    try:
        lower_select_query("unsafe_distinct", unsafe, schema, [])
    except UnsupportedDeterministicPlan:
        pass
    else:
        raise AssertionError("an unprojected ranking key must not alter DISTINCT identity")
    try:
        ReducedView("empty", "source", ())
    except ValueError:
        pass
    else:
        raise AssertionError("a reduction needs a grouping key or an aggregate")


def test_integer_literals_follow_text_column_affinity_in_both_operand_orders():
    from engine.prepared import scratch_database
    from engine.tables import TableQuery

    table = {"name": "items", "columns": ["code", "amount"],
             "rows": [["10", 10], ["2", 2], ["20", 20], ["note", 30], [None, None]]}
    schema = [{"table": "items", "name": name, "affinity": kind, "values": [row[i] for row in table["rows"]]}
              for i, (name, kind) in enumerate((("code", "TEXT"), ("amount", "INTEGER")))]
    code, amount = ColumnRef("items", "code", SQLType.TEXT), ColumnRef("items", "amount", SQLType.INTEGER)
    cases = [(Comparison(code, "=", Literal(2)), [("2",)]),
             (Comparison(Literal(2), "=", code), [("2",)]),
             (Comparison(code, "<", Literal(2)), [("10",)]),
             (Comparison(code, ">=", Literal(2)), [("2",), ("20",), ("note",)]),
             (Comparison(Literal(2), ">", code), [("10",)]),
             (Comparison(amount, "<", Literal("2")), [])]
    planner = TableQuery()
    for predicate, expected in cases:
        query = SelectQuery((SelectItem(code),), "items", where=predicate)
        plan = lower_select_query("text_affinity", query, schema, [])
        with scratch_database(), analysis_execution_context(None, "text-affinity", execution_mode="verify"):
            _, rows = planner.execute({"items": table}, schema, "", query=query, deterministic_plan=plan)
            _, direct = planner.execute({"items": table}, schema, "", query=query)
        assert rows == direct == expected


def test_python_operators_preserve_sql_boolean_text_and_none_group_state():
    from engine.deterministic.operators import TEXT, View

    assert TEXT(True) == "true"
    assert TEXT(False) == "false"
    assert TEXT(None) is None

    grouped = View("source", ("a", "a")).group_reduce(
        "grouped",
        key=lambda row: row,
        initial=lambda _row: None,
        step=lambda current, _row: "seen" if current is None else "seen-again",
    )
    assert grouped.rows == ("seen-again",)
    empty_count = View("empty", (), row_limit=0).reduce(
        "count", initial=0, step=lambda current, _row: current + 1
    )
    assert empty_count.rows == (0,)


def test_plan_canonicalizes_numeric_literals_and_rejects_ambiguous_is():
    assert LiteralValue(0.1).value == Decimal("0.1")
    for value in (
        float("nan"),
        Decimal("Infinity"),
        datetime(2026, 9, 10, tzinfo=UTC),
    ):
        try:
            LiteralValue(value)
        except (TypeError, ValueError):
            pass
        else:
            raise AssertionError(f"unsupported literal was accepted: {value!r}")

    original = _plan()
    views = list(original.views)
    views[2] = FilteredView(
        "total_amount_filtered",
        "total_amount_enriched",
        PredicateValue(
            ColumnValue("country", "name"), "IS", LiteralValue("France")
        ),
    )
    try:
        AnalysisPlan(original.slug, original.tables, tuple(views))
    except ValueError as exc:
        assert "IS/IS NOT supports only NULL and boolean literals" in str(exc)
    else:
        raise AssertionError("ambiguous IS comparison was accepted")


def test_typed_date_literals_compare_as_dates_in_generated_python():
    from engine.deterministic.runtime import execute_python, materialized_python_views

    tables = [
        {
            "name": "events",
            "columns": ["event_id", "occurred"],
            "rows": [
                [1, "2025-12-31"],
                [2, "2026-01-01"],
                [3, "2026-01-02 03:04:05"],
            ],
        }
    ]
    schema = [
        {
            "table": "events",
            "name": "event_id",
            "affinity": "INTEGER",
            "values": [1, 2, 3],
        },
        {
            "table": "events",
            "name": "occurred",
            "affinity": "TEXT",
            "is_date": True,
            "values": [
                "2025-12-31",
                "2026-01-01",
                "2026-01-02 03:04:05",
            ],
        },
    ]
    query = SelectQuery(
        (
            SelectItem(
                Aggregate("COUNT", Star()),
                "count",
            ),
        ),
        "events",
        where=Comparison(
            ColumnRef("events", "occurred", SQLType.DATE),
            ">=",
            Literal("2026-01-01", SQLType.DATE),
        ),
    )
    plan = lower_select_query("recent", query, schema, ())
    assert plan.views[1].predicate.right.value == date(2026, 1, 1)

    from sqlalchemy.pool import StaticPool

    from spider.probe.evalutil import build_mem_db

    raw = build_mem_db(tables)
    engine = create_engine(
        "sqlite+pysqlite://", creator=lambda: raw, poolclass=StaticPool
    )
    try:
        with engine.connect() as connection:
            generated = PythonEmitter().emit(plan)
            result = execute_python(
                generated,
                connection,
                schema_map={"conversation": "main"},
                row_limit=10_000,
            )
            # The one-sheet entry is read inside the filter stage, the first materialized one.
            kept = materialized_python_views(result, plan)[0]
            assert [row["events__occurred"] for row in kept] == [
                "2026-01-01",
                "2026-01-02 03:04:05",
            ]
            assert materialized_python_views(result, plan)[-1] == ({"count": 2},)
    finally:
        engine.dispose()


def test_development_debug_tree_contains_the_exact_executed_source():
    generated = PythonEmitter().emit(_plan())
    with tempfile.TemporaryDirectory() as directory:
        destination = generated.write_debug(directory, "c_" + "1" * 32, 3)
        assert (
            destination
            == Path(directory).resolve() / ("c_" + "1" * 32) / "total_amount"
        )
        assert (destination / generated.entrypoint).read_bytes() == generated.files[
            generated.entrypoint
        ].encode("utf-8")
        assert '"revision": 3' in (destination / "manifest.json").read_text(
            encoding="utf-8"
        )
        (destination / "stale.py").write_text("stale = True\n", encoding="utf-8")
        replaced = generated.write_debug(directory, "c_" + "1" * 32, 4)
        assert replaced == destination
        assert not (destination / "stale.py").exists()
        assert '"revision": 4' in (destination / "manifest.json").read_text(
            encoding="utf-8"
        )


def test_plan_accepts_a_prior_dependency_and_rejects_a_forward_reference():
    plan = _plan()
    views = list(plan.views)
    views[3] = CalculatedView(
        "total_amount_calculated",
        "total_amount_combined",
        (SelectedValue("gross_amount", ColumnValue("orders", "amount")),),
    )
    branched = AnalysisPlan(plan.slug, plan.tables, tuple(views))
    assert branched.views[3].source == "total_amount_combined"
    views[3] = CalculatedView(
        "total_amount_calculated",
        "total_amount_total",
        (SelectedValue("gross_amount", ColumnValue("orders", "amount")),),
    )
    try:
        AnalysisPlan(plan.slug, plan.tables, tuple(views))
        raise AssertionError("a forward view reference was accepted")
    except ValueError as exc:
        assert "input must precede" in str(exc)


def test_existing_typed_sql_ast_lowers_without_parsing_rendered_sql():
    amount = ColumnRef("orders", "amount", SQLType.REAL)
    query = SelectQuery(
        select=(
            SelectItem(
                Aggregate(
                    "SUM",
                    BinaryExpr(amount, "*", Literal(2.0, SQLType.REAL)),
                ),
                "total_amount",
            ),
        ),
        from_table="orders",
        joins=(
            Join(
                "customers",
                ColumnRef("orders", "customer_id", SQLType.INTEGER),
                ColumnRef("customers", "customer_id", SQLType.INTEGER),
            ),
        ),
        where=Comparison(amount, ">", Literal(Decimal(5), SQLType.REAL)),
    )
    schema = [
        {
            "table": "orders",
            "name": "order_id",
            "affinity": "INTEGER",
            "values": [10, 11],
        },
        {
            "table": "orders",
            "name": "customer_id",
            "affinity": "INTEGER",
            "values": [1, 1],
        },
        {
            "table": "orders",
            "name": "amount",
            "affinity": "REAL",
            "values": ["12.50", "7.50"],
        },
        {
            "table": "customers",
            "name": "customer_id",
            "affinity": "INTEGER",
            "values": [1],
        },
        {
            "table": "customers",
            "name": "name",
            "affinity": "TEXT",
            "values": ["Ada"],
        },
    ]
    foreign_keys = [
        {
            "from_table": "orders",
            "from_cols": ["customer_id"],
            "to_table": "customers",
            "to_cols": ["customer_id"],
        }
    ]
    plan = lower_select_query("total_amount", query, schema, foreign_keys)
    assert [type(view).__name__ for view in plan.views] == [
        "CombinedView",
        "FilteredView",
        "CalculatedView",
        "ReducedView",
    ]
    assert plan.table("orders").relationship("customer_id").target_table == "customers"
    wrapper = PythonEmitter().emit(plan).files["orders_customers.py"]
    assert "MULTIPLY(row.orders.amount, Decimal('2.0'))" in wrapper
    assert "total_amount_total = total_amount_calculated.reduce(" in wrapper


def test_spider_scalar_gold_runner_executes_the_selected_ast_with_python():
    """The Spider evaluator's python backend runs the chosen program's one plan (sql_rank.PoolSelection.trail) through
    serving's executor and grades it beside the rows the choice read."""
    from engine.prepared import current_database
    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Col
    from engine.program.lowering import to_query
    from engine.program.names import SUM
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sql_ast import render_query
    from engine.sql_candidate import ScoredQuery
    from engine.tables import TableQuery
    from spider.probe.full_eval import ast_predict
    from spider.probe.spider_eval import compare

    tables = [{"name": "orders", "columns": ["order_id", "amount"], "rows": [[1, 10], [2, 20], [3, None]]}]
    schema = [{"table": "orders", "name": "order_id", "affinity": "INTEGER", "values": [1, 2, 3]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [10, 20, None]}]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json(
        {"name": "", "tabs": [{"name": "orders", "rows": [["order_id", "amount"], [1, 10], [2, 20], [3, ""]]}]})))
    program = Agg(SUM, Col("t0", 1), "t0")
    query = to_query(program, catalog)
    candidate = ScoredQuery(query, render_query(query), 1.0, ("the total of amount",))

    class FakeEncoder:
        def ingest(self, input_tables, explicit_fks=()):
            return input_tables, tuple(explicit_fks)

        def schema(self, _tables, _foreign_keys):
            return schema, {}, {"orders": tables[0]}

        def select_query(self, _question, _tables):
            store = RequestTables(catalog, current_database().connection)
            return PoolSelection((candidate,), (0,), 0, programs=(program,), rows=(((30.0,),),),
                                 catalog=catalog, tables=store)

        def guard(self, _sql):
            return True, None

        def execute(self, table_map, schema_, sql, query=None, deterministic_plan=None):
            return TableQuery().execute(table_map, schema_, sql, query=query, deterministic_plan=deterministic_plan)

    evaluated = ast_predict(FakeEncoder(), tables, "total amount", schema_fks=(), execution_backend="auto",
                            python_row_limit=10_000)
    assert evaluated["ok"] is True, evaluated
    assert compare([[30]], evaluated["rows"])["scalar_exact"] is True, evaluated["rows"]
    assert evaluated["execution_backend_actual"] == "python"
    assert evaluated["python_sql_equal"] is True


def test_repeated_bound_outputs_preserve_sql_python_parity():
    from engine.tables import TableQuery
    from spider.probe.full_eval import _execute_python_candidate

    tables = [{"name": "people", "columns": ["id", "name"], "rows": [[1, "Ann"], [2, "Bo"]]}]
    schema = [{"table": "people", "name": "id", "affinity": "INTEGER", "values": [1, 2]},
              {"table": "people", "name": "name", "affinity": "TEXT", "values": ["Ann", "Bo"]}]
    identity = ColumnRef("people", "id", SQLType.INTEGER)
    name = ColumnRef("people", "name", SQLType.TEXT)
    query = SelectQuery((SelectItem(identity), SelectItem(name), SelectItem(identity)), "people")
    expected = [[1, "Ann", 1], [2, "Bo", 2]]
    plan = lower_select_query("requested_people", query, schema, ())
    python_rows = _execute_python_candidate(TableQuery(), plan, {"people": tables[0]}, schema)
    database = RequestDatabase()
    try:
        from engine.sql_ast import render_query
        connection = database.load({"people": tables[0]}, schema)
        sql_rows = [list(row) for row in connection.execute(render_query(query))]
    finally:
        database.close()
    assert python_rows == sql_rows == expected


def test_named_population_identity_preserves_sql_python_parity():
    from engine.sql_ast import render_query
    from engine.tables import TableQuery
    from spider.probe.full_eval import _execute_python_candidate
    tables = [{"name": "dogs", "columns": ["id", "name"], "rows": [[1, "Rex"], [2, "Rex"], [3, "Bo"]]},
              {"name": "treatments", "columns": ["id", "dog_id"], "rows": [[10, 1], [11, 1], [12, 2], [13, None]]}]
    schema = [{"table": table["name"], "name": name, "affinity": "TEXT" if name == "name" else "INTEGER",
               "values": [row[index] for row in table["rows"]]}
              for table in tables for index, name in enumerate(table["columns"])]
    identity = ColumnRef("dogs", "id", SQLType.INTEGER)
    child = ColumnRef("treatments", "dog_id", SQLType.INTEGER)
    query = SelectQuery((SelectItem(Aggregate("COUNT", identity, distinct=True)),), "dogs",
                        joins=(Join("treatments", child, identity),))
    plan = lower_select_query("treated_dogs", query, schema, ())
    tablemap = {table["name"]: table for table in tables}
    python_rows = _execute_python_candidate(TableQuery(), plan, tablemap, schema)
    database = RequestDatabase()
    try:
        sql_rows = [list(row) for row in database.load(tablemap, schema).execute(render_query(query))]
    finally:
        database.close()
    assert python_rows == sql_rows == [[2]]


def test_distinct_count_excludes_null_and_keeps_group_states_separate():
    table = TableSpec("items", "Item", "items", "conversation",
                      (ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),
                       ColumnSpec("kind", "kind", SQLType.TEXT), ColumnSpec("value", "value", SQLType.INTEGER)))
    statements = ["CREATE TABLE conversation.items (id INTEGER PRIMARY KEY, kind TEXT, value INTEGER)",
                  "INSERT INTO conversation.items VALUES (1, 'A', NULL), (2, 'A', 1), (3, 'A', 1), "
                  "(4, 'B', 1), (5, 'B', 2), (6, 'B', NULL)"]
    for grouped, expected in ((False, ({"n": 2},)), (True, ({"kind": "A", "n": 1}, {"kind": "B", "n": 2}))):
        plan = AnalysisPlan("unique_values", (table,),
                            (CombinedView("unique_values_combined", ("items",)),
                             ReducedView("unique_values_counts", "unique_values_combined",
                                         (AggregateValue("n", "COUNT", ColumnValue("items", "value"), distinct=True),),
                                         (SelectedValue("kind", ColumnValue("items", "kind")),) if grouped else ())))
        for mode in ("sql", "python", "verify"):
            result = _execute_fixture(plan, statements, mode, 6)
            assert result.rows == expected, (mode, result.rows)
        if not grouped:
            empty = _execute_fixture(plan, statements[:1], "verify", 0)
            assert empty.rows == ({"n": 0},), empty.rows
    try:
        AggregateValue("n", "COUNT", distinct=True)
    except ValueError:
        pass
    else:
        raise AssertionError("distinct counting without an operand must be rejected")


def test_spider_backend_parity_preserves_blank_text_and_null_as_different_cells():
    from engine.tables import TableQuery
    from spider.probe.full_eval import _execute_python_candidate
    from spider.probe.evalutil import build_mem_db

    tables = [{"name": "items", "columns": ["id", "label"],
               "rows": [[1, ""], [2, None], [3, "Korea"]]}]
    schema = [
        {"table": "items", "name": "id", "affinity": "INTEGER", "values": [1, 2, 3]},
        {"table": "items", "name": "label", "affinity": "TEXT", "values": ["", None, "Korea"]},
    ]
    label = ColumnRef("items", "label", SQLType.TEXT)
    queries = [
        (SelectQuery((SelectItem(label, "label"),), "items"),
         'SELECT label FROM items', [[""], [None], ["Korea"]]),
        (SelectQuery((SelectItem(label, "label"),
                      SelectItem(Aggregate("COUNT", label), "n")),
                     "items", group_by=(label,)),
         'SELECT label, COUNT(label) FROM items GROUP BY label',
         [[None, 0], ["", 1], ["Korea", 1]]),
    ]
    for query, sql, expected in queries:
        plan = lower_select_query("cells", query, schema, ())
        python_rows = _execute_python_candidate(TableQuery(), plan, {"items": tables[0]}, schema)
        database = RequestDatabase()
        try:
            sql_rows = [list(row) for row in database.load({"items": tables[0]}, schema).execute(sql)]
        finally:
            database.close()
        assert sorted(map(repr, python_rows)) == sorted(map(repr, expected))
        assert sorted(map(repr, python_rows)) == sorted(map(repr, sql_rows))
    # Correcting candidate parity must not silently change independent gold.
    gold = build_mem_db(tables)
    try:
        assert list(gold.execute('SELECT label FROM items')) == [(None,), (None,), ("Korea",)]
    finally:
        gold.close()


def test_auto_grades_the_served_python_answer_when_a_limit_cutoff_ties():
    """Gold grading must observe serving, not silently substitute the candidates' answer.

    A top-1 ranking keeps every tied row (the program language's ranks: engine/program/lowering.py). When the rows
    the choice read hold only one of them, the evaluator grades what AUTO serves, the chosen program's plan, and
    reports the divergence rather than grading it away. Verify fails hard.
    """
    from engine.prepared import current_database
    from engine.program.catalog import Catalog
    from engine.program.language import Col, Rank
    from engine.program.lowering import to_query
    from engine.program.names import COUNT, ENTITY_GROUP
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sql_ast import render_query
    from engine.sql_candidate import ScoredQuery
    from engine.tables import TableQuery
    from spider.probe.full_eval import ast_predict

    tables = [{"name": "courses", "columns": ["course_name"], "rows": [["rs"], ["ai"]]}]
    schema = [{"table": "courses", "name": "course_name", "affinity": "TEXT", "values": ["rs", "ai"]}]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json(
        {"name": "", "tabs": [{"name": "courses", "rows": [["course_name"], ["rs"], ["ai"]]}]})))
    program = Rank(ENTITY_GROUP, "t0", key=Col("t0", 0), function=COUNT)
    query = to_query(program, catalog)
    candidate = ScoredQuery(query, render_query(query), 1.0, ("the course_name with the most lines",))

    class TiedEncoder:
        def ingest(self, input_tables, explicit_fks=()):
            return input_tables, tuple(explicit_fks)

        def schema(self, _tables, _foreign_keys):
            return schema, {}, {"courses": tables[0]}

        def select_query(self, _question, _tables):
            # The rows the choice read: one of the two tied courses.
            store = RequestTables(catalog, current_database().connection)
            return PoolSelection((candidate,), (0,), 0, programs=(program,), rows=((("rs", 1),),),
                                 catalog=catalog, tables=store)

        def guard(self, _sql):
            return True, None

        def execute(self, table_map, schema_, sql, query=None, deterministic_plan=None):
            return TableQuery().execute(table_map, schema_, sql, query=query, deterministic_plan=deterministic_plan)

    evaluated = ast_predict(
        TiedEncoder(), tables, "course with most enrollments",
        schema_fks=(), execution_backend="auto", python_row_limit=10_000,
    )
    assert evaluated["ok"] is True, evaluated
    assert evaluated["rows"] == [["ai", 1], ["rs", 1]], evaluated["rows"]     # what AUTO serves: both tied rows
    assert evaluated["execution_backend_actual"] == "python"
    assert evaluated["python_sql_equal"] is False           # the divergence is recorded
    assert not evaluated.get("python_fallback_reason")

    verified = ast_predict(
        TiedEncoder(), tables, "course with most enrollments",
        schema_fks=(), execution_backend="verify", python_row_limit=10_000,
    )
    assert verified["ok"] is False                          # verify never papers over it


def test_lowering_uses_the_joined_relationship_when_two_edges_share_tables():
    query = SelectQuery(
        select=(SelectItem(ColumnRef("customers", "name", SQLType.TEXT), "name"),),
        from_table="orders",
        joins=(
            Join(
                "customers",
                ColumnRef("orders", "billing_customer_id", SQLType.INTEGER),
                ColumnRef("customers", "customer_id", SQLType.INTEGER),
            ),
        ),
    )
    schema = [
        {"table": "orders", "name": "order_id", "affinity": "INTEGER"},
        {"table": "orders", "name": "owner_id", "affinity": "INTEGER"},
        {
            "table": "orders",
            "name": "billing_customer_id",
            "affinity": "INTEGER",
        },
        {"table": "customers", "name": "customer_id", "affinity": "INTEGER"},
        {"table": "customers", "name": "name", "affinity": "TEXT"},
    ]
    foreign_keys = [
        {
            "from_table": "orders",
            "from_col": "owner_id",
            "to_table": "customers",
            "to_col": "customer_id",
        },
        {
            "from_table": "orders",
            "from_col": "billing_customer_id",
            "to_table": "customers",
            "to_col": "customer_id",
        },
    ]
    for column in schema:
        column["values"] = [1] if column["affinity"] == "INTEGER" else ["Ada"]
    plan = lower_select_query("billing_name", query, schema, foreign_keys)
    assert [item.attribute for item in plan.table("orders").relationships] == [
        "billing_customer_id"
    ]
    sql = SQLEmitter({"conversation": "conversation"}).emit(plan).source
    assert (
        '"orders"."billing_customer_id" = "conversation"."customers"."customer_id"'
        in sql
    )
    assert '"orders"."owner_id" = ' not in sql


def test_execution_record_is_request_local_and_cleared_with_its_context():
    descriptor = {"slug": "total_amount", "revision": 1, "dataset_version": "d1"}
    assert current_execution_record() is None
    with analysis_execution_context(descriptor, "c_" + "2" * 32):
        set_execution_record({"mode": "python"})
        assert current_execution_record() == {"mode": "python"}
    assert current_execution_record() is None


def test_multihop_enrichment_projects_only_the_declared_object():
    original = _plan()
    views = list(original.views)
    views[1] = EnrichedView(
        "total_amount_enriched",
        "total_amount_combined",
        (Enrichment("country", "orders", ("city", "country")),),
    )
    plan = AnalysisPlan(original.slug, original.tables, tuple(views))
    generated = SQLEmitter().emit(plan)
    enriched_sql = generated.statements[1]
    assert 'JOIN "knowledgebase"."city"' in enriched_sql
    assert 'JOIN "knowledgebase"."country"' in enriched_sql
    assert 'AS "city__qid"' not in enriched_sql
    assert 'AS "country__qid"' in enriched_sql
    assert "city__qid" not in plan.view_columns()["total_amount_enriched"]


def test_a_computed_column_names_where_the_rows_it_adds_up_stand():
    """What another tab's rows come to for each line is a computed column, and its sheet names where those rows stand, the
    stage of the plan that shows them or their table, after the sheet whose lines it shows (``EnrichedView.beside``,
    docs/SHEETS_AS_REASONING.md SR23): it is read for the sheets alone, and either program is what it is without it. Refused:
    a stage that comes after the view, a view that looks its columns up in a reference, and what is no name."""
    plan = _plan()

    def named(beside, computed=True):
        views = list(plan.views)
        views[1] = replace(views[1], computed=computed, beside=beside)
        return AnalysisPlan(plan.slug, plan.tables, tuple(views))
    alone, one, two = named(()), named(("customers",)), named(["customers", "total_amount_combined"])
    inputs = [one_plan.stage_manifest()["view_inputs"]["total_amount_enriched"] for one_plan in (alone, one, two)]
    assert inputs == [["total_amount_combined"], ["total_amount_combined", "customers"], ["total_amount_combined", "customers", "total_amount_combined"]], inputs
    assert [SQLEmitter().emit(one_plan).statements for one_plan in (one, two)] == [SQLEmitter().emit(alone).statements] * 2
    for refused, said in ((lambda: named(("total_amount_filtered",)), "must precede the view"), (lambda: named(("customers",), computed=False), "only what a view computes"), (lambda: named(("no name",)), "view name")):
        try:
            refused()
        except ValueError as error:
            assert said in str(error), error
        else:
            raise AssertionError(said)


def test_enrichment_reroots_through_an_object_already_loaded_by_combined():
    original = _plan()
    customers = replace(
        original.table("customers"),
        columns=original.table("customers").columns
        + (ColumnSpec("country", "country", SQLType.TEXT),),
        relationships=(
            RelationshipSpec("country", "country", ("country",), ("qid",)),
        ),
    )
    plan = AnalysisPlan(
        "customer_country",
        (original.table("orders"), customers, *original.tables[2:]),
        (
            CombinedView(
                "customer_country_combined", ("orders", "customers")
            ),
            EnrichedView(
                "customer_country_enriched",
                "customer_country_combined",
                (
                    Enrichment(
                        "country",
                        "orders",
                        ("customer_id", "country"),
                    ),
                ),
            ),
            ProjectedView(
                "customer_country_result",
                "customer_country_enriched",
                (
                    SelectedValue(
                        "country", ColumnValue("country", "name")
                    ),
                ),
            ),
        ),
    )
    wrapper = PythonEmitter().emit(plan).files["orders_customers.py"]
    assert "selectinload(Customer.country)" in wrapper
    assert "selectinload(Order.customer_id)" not in wrapper


def test_relationship_join_predicates_cannot_capture_unrelated_tables():
    original = _plan()
    orders = original.table("orders")
    invalid_customer = replace(
        orders.relationship("customer_id"),
        condition=PredicateValue(
            ColumnValue("orders", "customer_id"),
            "=",
            ColumnValue("city", "qid"),
        ),
    )
    orders = replace(
        orders,
        relationships=(invalid_customer, orders.relationship("city")),
    )
    try:
        AnalysisPlan(original.slug, (orders,) + original.tables[1:], original.views)
    except ValueError as exc:
        assert "table 'city' is unavailable" in str(exc)
    else:
        raise AssertionError("relationship captured an unrelated table")


def test_custom_orm_join_uses_python_spelling_for_sql_is_predicates():
    original = _plan()
    orders = original.table("orders")
    customer = orders.relationship("customer_id")
    custom_customer = replace(
        customer,
        condition=JunctionValue(
            "AND",
            (
                PredicateValue(
                    BinaryValue(
                        ColumnValue("orders", "customer_id"),
                        "+",
                        LiteralValue(0),
                    ),
                    "=",
                    ColumnValue("customers", "customer_id"),
                ),
                PredicateValue(
                    ColumnValue("customers", "name"),
                    "IS NOT",
                    LiteralValue(None),
                ),
            ),
        ),
    )
    orders = replace(
        orders,
        relationships=(custom_customer, orders.relationship("city")),
    )
    plan = replace(original, tables=(orders, *original.tables[1:]))
    package = PythonEmitter().emit(plan)
    source = package.files["orders.py"]
    assert "Customer.name != None" in source
    assert "Customer.name IS NOT None" not in source

    engine = _sqlite_engine()
    with engine.begin() as connection:
        for schema in ("conversation", "knowledgebase"):
            connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {schema}")
        connection.exec_driver_sql(
            "CREATE TABLE conversation.orders "
            "(order_id INTEGER, customer_id INTEGER, amount NUMERIC, city TEXT)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE conversation.customers (customer_id INTEGER, name TEXT)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE knowledgebase.city (qid TEXT, name TEXT, country TEXT)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE knowledgebase.country (qid TEXT, name TEXT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation.customers VALUES (1, 'Ada')"
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation.orders VALUES (10, 1, 12.5, 'Q90')"
        )
        connection.exec_driver_sql(
            "INSERT INTO knowledgebase.city VALUES ('Q90', 'Paris', 'Q142')"
        )
        connection.exec_driver_sql(
            "INSERT INTO knowledgebase.country VALUES ('Q142', 'France')"
        )
        result = DeterministicAnalysis(
            plan, conversation_schema="conversation"
        ).run(connection, mode="verify", estimated_rows=1)
    assert result.rows == ({"total_amount": Decimal("25.00000000000000000000")},)


def test_both_programs_compute_exactly_on_the_request_database():
    """SQLite has no exact decimal type: a REAL column is decimal text, and the SQL program computes through the
    decimal functions (engine/prepared.py). Text compared as text puts '10.5' below '9.75', a float average of
    two large integers loses the half, and a float division rounds away the last places; each stage of both
    programs must agree exactly (verify) and equal the decimal gold."""
    from engine.deterministic.context import analysis_execution_context
    from engine.sql_ast import BinaryExpr
    from engine.tables import TableQuery

    rows = [[1, Decimal("10.5"), 9007199254740993], [2, Decimal("9.75"), 9007199254740994],
            [3, Decimal("100"), 3], [4, None, 4]]
    table = {"name": "ledger", "columns": ["id", "amount", "units"], "rows": rows}
    schema = [{"table": "ledger", "name": name, "affinity": affinity, "values": [row[index] for row in rows]}
              for index, (name, affinity) in enumerate((("id", "INTEGER"), ("amount", "REAL"),
                                                         ("units", "INTEGER")))]
    amount = ColumnRef("ledger", "amount", SQLType.REAL)
    units = ColumnRef("ledger", "units", SQLType.INTEGER)
    identity = ColumnRef("ledger", "id", SQLType.INTEGER)
    cases = (
        (SelectQuery((SelectItem(identity),), "ledger",
                     where=Comparison(amount, ">", Literal(Decimal("9.8"), SQLType.REAL))),
         [(1,), (3,)]),
        (SelectQuery((SelectItem(identity), SelectItem(amount)), "ledger",
                     order_by=(OrderTerm(amount, "DESC"),), limit=3),
         [(3, Decimal("100")), (1, Decimal("10.5")), (2, Decimal("9.75"))]),
        (SelectQuery((SelectItem(Aggregate("AVG", units), "average"),), "ledger",
                     where=Comparison(units, ">", Literal(10, SQLType.INTEGER))),
         [(Decimal("9007199254740993.5"),)]),
        (SelectQuery((SelectItem(BinaryExpr(Literal(1, SQLType.INTEGER), "/", units), "third"),), "ledger",
                     where=Comparison(identity, "=", Literal(3, SQLType.INTEGER))),
         [(Decimal("0.33333333333333333333"),)]),
        (SelectQuery((SelectItem(Aggregate("SUM", amount), "total"),
                      SelectItem(Aggregate("MAX", amount), "largest")), "ledger"),
         [(Decimal("120.25"), Decimal("100"))]),
    )
    for index, (query, expected) in enumerate(cases):
        plan = lower_select_query(f"exact_{index}", query, schema, ())
        with analysis_execution_context(None, "c_" + "2" * 32, execution_mode="verify"):
            columns, served = TableQuery().execute({"ledger": table}, schema, "", deterministic_plan=plan)
        assert served == expected, (index, served)


def test_an_average_of_converted_rows_runs_in_both_programs():
    # "average order amount in US dollars" (2026-10-02): each amount is converted at its currency's rate,
    # then the converted amounts are averaged: (310 * 1.25 + 100 * 2 + 94 * 1.25) / 3 = 235. The rates are
    # exact in binary, as SQLite's REAL storage reads them; production stores NUMERIC.
    from engine.sql_ast import BinaryExpr, Join

    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    rate = ColumnRef("fx", "rate_to_usd", SQLType.REAL)
    query = SelectQuery(
        select=(SelectItem(Aggregate("AVG", BinaryExpr(amount, "*", rate)), "average_usd"),),
        from_table="orders",
        joins=(Join("fx", ColumnRef("orders", "currency", SQLType.TEXT),
                    ColumnRef("fx", "currency_code", SQLType.TEXT)),),
    )
    schema = [
        {"table": "orders", "name": "order_id", "affinity": "INTEGER", "values": [1, 2, 3]},
        {"table": "orders", "name": "currency", "affinity": "TEXT", "values": ["EUR", "GBP", "EUR"]},
        {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [310, 100, 94]},
        {"table": "fx", "name": "currency_code", "affinity": "TEXT", "values": ["EUR", "GBP"]},
        {"table": "fx", "name": "rate_to_usd", "affinity": "REAL", "values": ["1.25", "2"]},
    ]
    foreign_keys = [{"from_table": "orders", "from_cols": ["currency"],
                     "to_table": "fx", "to_cols": ["currency_code"]}]
    plan = lower_select_query("average_usd", query, schema, foreign_keys)
    result = _execute_fixture(plan, [
        "CREATE TABLE conversation.orders (order_id INTEGER, currency TEXT, amount INTEGER)",
        "CREATE TABLE conversation.fx (currency_code TEXT, rate_to_usd NUMERIC)",
        "INSERT INTO conversation.orders VALUES (1, 'EUR', 310), (2, 'GBP', 100), (3, 'EUR', 94)",
        "INSERT INTO conversation.fx VALUES ('EUR', 1.25), ('GBP', 2)",
    ])
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert [Decimal(str(row["average_usd"])) for row in result.rows] == [Decimal("235")], result.rows


def test_a_top_1_ranking_keeps_every_tied_row_in_both_programs():
    # "which customer placed the most orders" (customer-orders, 2026-10-02): five customers tie at three
    # orders and one was served. A top-1 ranking that keeps every tied row (SelectQuery.with_ties, as the
    # program language's ranks are: engine/program/lowering.py) keeps them in both programs, the SQL with
    # RANK() and the Python program by comparing the ranking keys, in the same order.
    from engine.sql_ast import render_query

    customer = ColumnRef("orders", "customer", SQLType.TEXT)
    count = Aggregate("COUNT", Star())
    ranked = SelectQuery(
        (SelectItem(customer, "customer"), SelectItem(count, "orders")), "orders", group_by=(customer,),
        order_by=(OrderTerm(count, "DESC"),), limit=1,
    )
    served = replace(ranked, with_ties=True)
    assert "RANK() OVER" in render_query(served)
    schema = [{"table": "orders", "name": "order_id", "affinity": "INTEGER", "values": [1, 2, 3, 4, 5]},
              {"table": "orders", "name": "customer", "affinity": "TEXT",
               "values": ["Bo", "Ada", "Cy", "Ada", "Bo"]}]
    statements = [
        "CREATE TABLE conversation.orders (order_id INTEGER, customer TEXT)",
        "INSERT INTO conversation.orders VALUES (1, 'Bo'), (2, 'Ada'), (3, 'Cy'), (4, 'Ada'), (5, 'Bo')",
    ]
    result = _execute_fixture(lower_select_query("most_orders", served, schema, ()), statements,
                              estimated_rows=5)
    assert result.mode.value == "verify"                       # both programs ran and agreed, in order
    assert [tuple(row.values()) for row in result.rows] == [("Ada", 2), ("Bo", 2)], result.rows
    # Contrast: a plain LIMIT 1 keeps one row.
    single = _execute_fixture(lower_select_query("most_orders", ranked, schema, ()), statements,
                              estimated_rows=5)
    assert [tuple(row.values()) for row in single.rows] == [("Ada", 2)], single.rows
    # Negative: WITH TIES is not valid without an order to rank by.
    try:
        render_query(replace(ranked, order_by=(), with_ties=True))
    except ValueError as exc:
        assert "WITH TIES" in str(exc), exc
    else:
        raise AssertionError("rendered WITH TIES without an ORDER BY")


def test_a_ranking_by_a_value_it_does_not_show_runs_in_both_programs():
    # 230 of the readers' 1,052 chosen calibration queries (2026-10-21) rank by a value they do not show ("the 2
    # customer names by total spend" sorts by SUM(amount) and shows the names; "What is the highest purchase cost?"
    # read as the cost of the most valuable asset), and the Python program refused every one. The ranking value
    # is computed beside the shown values and the sort keeps only the shown ones, in the same step, so both
    # programs return what the query does, in its order.
    import sqlite3

    from engine.deterministic.plan import SortedView, SortValue
    from engine.sql_ast import render_query

    customer = ColumnRef("orders", "customer", SQLType.TEXT)
    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    spend = Aggregate("SUM", amount)
    schema = [{"table": "orders", "name": "order_id", "affinity": "INTEGER", "values": [1, 2, 3, 4, 5]},
              {"table": "orders", "name": "customer", "affinity": "TEXT", "values": ["Bo", "Ada", "Cy"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [40, 25, 60]}]
    rows = [(1, "Bo", 40), (2, "Ada", 25), (3, "Cy", 60), (4, "Ada", 50), (5, "Bo", 10)]
    statements = ["CREATE TABLE conversation.orders (order_id INTEGER, customer TEXT, amount INTEGER)",
                  "INSERT INTO conversation.orders VALUES " + ", ".join(map(str, rows))]

    def served(query):
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE orders (order_id INTEGER, customer TEXT, amount INTEGER)")
        connection.executemany("INSERT INTO orders VALUES (?, ?, ?)", rows)
        return connection.execute(render_query(query)).fetchall()

    top_spenders = SelectQuery((SelectItem(customer),), "orders", group_by=(customer,),
                               order_by=(OrderTerm(spend, "DESC"),), limit=2)
    largest_order = SelectQuery((SelectItem(customer),), "orders", order_by=(OrderTerm(amount, "DESC"),), limit=1)
    leader = replace(top_spenders, limit=1, with_ties=True)
    for name, query, expected in (("top_spenders", top_spenders, [("Ada",), ("Cy",)]),
                                  ("largest_order", largest_order, [("Cy",)]),
                                  ("leader", leader, [("Ada",)])):
        plan = lower_select_query(name, query, schema, ())
        assert plan.views[-1].shown == ("customer",), plan.views[-1]
        result = _execute_fixture(plan, statements, estimated_rows=5)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed, in order
        assert [tuple(row.values()) for row in result.rows] == expected == served(query), (name, result.rows)
    # Contrast: a ranking that shows its value keeps a plain sort, with the value in the result.
    shown = lower_select_query("shown", replace(top_spenders, select=(SelectItem(customer), SelectItem(spend))),
                               schema, ())
    assert shown.views[-1].shown == ()
    # Negative: a sort shows only values of the view it sorts.
    plan = lower_select_query("top_spenders", top_spenders, schema, ())
    try:
        replace(plan, views=plan.views[:-1] + (
            SortedView(plan.views[-1].name, plan.views[-1].source, (SortValue(ViewValue("rank_1"), True),),
                       2, 0, ("nowhere",)),))
    except ValueError as exc:
        assert "shows only values" in str(exc), exc
    else:
        raise AssertionError("a sort showed a value its source lacks")


def test_a_weekday_comparison_runs_in_both_programs():
    # "How many transfers were signed on a weekend?" (2026-12-22: nothing read a day of the week, and the count kept
    # every line): the day of the week of each date, Monday 1 to Sunday 7, by one whole-number arithmetic in the SQL
    # program and in the Python program.
    from engine.sql_ast import BooleanExpr, DatePart

    signed = ColumnRef("transfers", "signed", SQLType.DATE)
    weekday = DatePart("weekday", signed)
    schema = [{"table": "transfers", "name": "hospital", "affinity": "TEXT", "values": ["Mayo", "Charite", "Toronto"]},
              {"table": "transfers", "name": "signed", "affinity": "TEXT", "is_date": True,
               "values": ["2026-08-04", "2026-08-08", "2026-08-09"]}]
    rows = ["CREATE TABLE conversation.transfers (hospital TEXT, signed DATE)",
            "INSERT INTO conversation.transfers VALUES ('Mayo', '2026-08-04'), ('Charite', '2026-08-08'), "
            "('Toronto', '2026-08-09'), ('Cleveland', '2024-02-29'), ('Oslo', '2000-01-01'), ('Lyon', NULL)"]
    weekend = SelectQuery((SelectItem(Aggregate("COUNT", Star()), "transfers"),), "transfers",
                          where=BooleanExpr("OR", (Comparison(weekday, "=", Literal(6, SQLType.INTEGER)),
                                                   Comparison(weekday, "=", Literal(7, SQLType.INTEGER)))))
    result = _execute_fixture(lower_select_query("weekend", weekend, schema, ()), rows, estimated_rows=6)
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert [tuple(row.values()) for row in result.rows] == [(3,)], result.rows     # 8 and 9 August 2026, 1 January 2000
    tuesday = SelectQuery((SelectItem(Aggregate("COUNT", Star()), "transfers"),), "transfers",
                          where=Comparison(weekday, "=", Literal(2, SQLType.INTEGER)))
    result = _execute_fixture(lower_select_query("tuesday", tuesday, schema, ()), rows, estimated_rows=6)
    assert result.mode.value == "verify"
    assert [tuple(row.values()) for row in result.rows] == [(1,)], result.rows     # 4 August 2026; 29 February 2024 is a Thursday


def test_a_time_of_day_runs_in_both_programs():
    # "How many respondents have a submitted at before 6 am" and "which hour of the day has the most respondents by
    # submitted at" (the generated sweep over DataBench's training tables, 2026-12-23: 2 of 25 right): the store holds
    # each line's hour of the day (engine/program/store.py hour_column) once a query reads it, so a part of the day is
    # plain comparisons of that whole number and the hours as the groups a grouping by it, which both programs run with
    # the operators they had. A cell that writes no time is NULL there: no comparison passes it and no group holds it.
    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program.catalog import Catalog
    from engine.program.execute import prepare, run
    from engine.program.language import Agg, Breakdown, Col, Compare, Groups, InHours, Rank
    from engine.program.lowering import to_plan
    from engine.program.names import AVG, COUNT, ENTITY_GROUP, GRAIN_HOUR, GRAIN_MONTH, GRAIN_WEEK, GT, HIGHEST, LT, SUM
    from engine.program.store import RequestTables, hour_column
    from engine.sheet import compile_workbook, workbook_from_json
    from sqlalchemy.pool import StaticPool

    rows = [["Name", "Submitted At", "Score"], ["Ann", "2023-01-07 05:59:00+00:00", 1.0], ["Bo", "2023-01-07 06:00:00+00:00", 2.0],
            ["Cy", "2023-01-08 09:15:00+00:00", 3.0], ["Di", "2023-01-08 16:59:59+00:00", 4.0], ["Ed", "2023-01-09 17:00:00+00:00", 5.0],
            ["Flo", "2023-01-09 20:00:00+00:00", 6.0], ["Hal", "", 8.0], ["Ida", "2023-01-11", 9.0], ["Kim", "2023-01-12 09:45:00+00:00", 11.0]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    t, at, score = "t0", Col("t0", 1), Col("t0", 2)
    forms = (     # the hours 5 6 9 16 17 20 - - 9: Hal's blank and Ida's day alone write no time
        (Agg(COUNT, None, t, (InHours(at, end=6),)), [(1,)]),
        (Agg(COUNT, None, t, (InHours(at, start=20),)), [(1,)]),
        (Agg(SUM, score, t, (InHours(at, start=9, end=17), Compare(score, LT, 10.0))), [(7.0,)]),     # Cy's 3 and Di's 4; Kim's 11 above 10
        (Rank(ENTITY_GROUP, t, HIGHEST, (), None, key=at, function=COUNT, grain=GRAIN_HOUR), [(9, 2)]),
        (Rank(ENTITY_GROUP, t, HIGHEST, (), score, key=at, function=AVG, grain=GRAIN_HOUR), [(9, 7.0)]),     # Cy's 3 and Kim's 11; Flo's 6 at 20:00
        (Breakdown(COUNT, None, t, (at,), grain=GRAIN_HOUR), [(5, 1), (6, 1), (9, 2), (16, 1), (17, 1), (20, 1)]),
        # the hours a figure of their own keeps, and the days' weeks, counted, kept and at the top (language.Groups.grain)
        (Groups(t, at, COUNT, (), None, GT, 1.0, True, grain=GRAIN_HOUR), [(9,)]),
    )
    dated = (
        (Breakdown(SUM, score, t, (at,), grain=GRAIN_WEEK), [("2023-01-02", 10.0), ("2023-01-09", 31.0)]),
        (Rank(ENTITY_GROUP, t, HIGHEST, (), score, key=at, function=SUM, grain=GRAIN_WEEK), [("2023-01-09", 31.0)]),
        (Groups(t, at, SUM, (), score, GT, 20.0, True, grain=GRAIN_WEEK), [("2023-01-09",)]),
        (Groups(t, at, SUM, (), score, GT, 20.0, grain=GRAIN_MONTH), [(1.0,)]),
    )
    for program, expected in dated:
        tables = RequestTables(catalog)
        prepare(program, tables)
        plan = to_plan(program, catalog)
        shared = SharedConnection(tables.connection)
        engine = create_engine("sqlite+pysqlite://", creator=lambda shared=shared: shared, poolclass=StaticPool)
        result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet").run(engine, mode=ExecutionMode.VERIFY, estimated_rows=len(rows))
        assert result.mode.value == "verify", program
        number = lambda value: float(value) if isinstance(value, (int, float, Decimal)) else value     # noqa: E731
        assert [tuple(map(number, row.values())) for row in result.rows] == expected == [tuple(map(number, row)) for row in run(program, tables).rows], (program, result.rows)
    for program, expected in forms:
        tables = RequestTables(catalog)
        prepare(program, tables)
        plan = to_plan(program, catalog)
        assert hour_column(1) in {column.name for table in plan.tables for column in table.columns}, program
        shared = SharedConnection(tables.connection)
        engine = create_engine("sqlite+pysqlite://", creator=lambda shared=shared: shared, poolclass=StaticPool)
        result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet").run(engine, mode=ExecutionMode.VERIFY, estimated_rows=len(rows))
        assert result.mode.value == "verify", program     # both programs ran, every stage compared
        assert [tuple(float(value) if isinstance(value, (str, Decimal)) else value for value in row.values()) for row in result.rows] == expected, (program, result.rows)
        assert [tuple(row) for row in run(program, tables).rows] == expected, program     # the typed query alike


def test_a_day_of_the_month_comparison_runs_in_both_programs():
    # "How many talks have a recorded date on day 15 of any month" (Ted: 229) was the count of the dates holding the
    # letters "15", the year 2015 too (525; the generated sweep, 2026-12-23): the day of the month of each date, read
    # from its ISO text by the SQL program (sql_ast.day_of_date_sql) and by the Python program (operators.DAY) alike;
    # a time of day does not move it, and no date is on no day. Contrast: the month of the same dates is another
    # condition. Negative: no 31st among them, no line.
    from engine.sql_ast import BooleanExpr, DatePart

    recorded = ColumnRef("talks", "recorded", SQLType.DATE)
    schema = [{"table": "talks", "name": "title", "affinity": "TEXT", "values": ["a", "b", "c"]},
              {"table": "talks", "name": "recorded", "affinity": "TEXT", "is_date": True, "values": ["2015-03-15", "2015-04-02", "2016-01-15 10:00:00"]}]
    rows = ["CREATE TABLE conversation.talks (title TEXT, recorded DATE)",
            "INSERT INTO conversation.talks VALUES ('a', '2015-03-15'), ('b', '2015-04-02'), ('c', '2016-01-15 10:00:00'), "
            "('d', NULL), ('e', '2020-02-15'), ('f', '2015-12-01'), ('g', '2021-07-30')"]

    def counted(where):
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "talks"),), "talks", where=where)

    day = DatePart("day", recorded)
    for name, query, expected in (
            ("fifteenth", counted(Comparison(day, "=", Literal(15, SQLType.INTEGER))), [(3,)]),         # a, c at 10:00, e
            ("first", counted(Comparison(day, "=", Literal(1, SQLType.INTEGER))), [(1,)]),              # f
            ("thirty_first", counted(Comparison(day, "=", Literal(31, SQLType.INTEGER))), [(0,)]),
            ("fifteenth_in_2015", counted(BooleanExpr("AND", (Comparison(day, "=", Literal(15, SQLType.INTEGER)),
                                                              Comparison(DatePart("year", recorded), "=", Literal(2015, SQLType.INTEGER))))), [(1,)]),   # a
            ("march", counted(Comparison(DatePart("month", recorded), "=", Literal(3, SQLType.INTEGER))), [(1,)])):
        result = _execute_fixture(lower_select_query(name, query, schema, ()), rows, estimated_rows=7)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (name, result.rows)
    listed = SelectQuery((SelectItem(ColumnRef("talks", "title", SQLType.TEXT), "title"),), "talks",
                         where=Comparison(day, "=", Literal(15, SQLType.INTEGER)), order_by=(OrderTerm(ColumnRef("talks", "title", SQLType.TEXT)),))
    result = _execute_fixture(lower_select_query("listed", listed, schema, ()), rows, estimated_rows=7)
    assert result.mode.value == "verify" and [tuple(row.values()) for row in result.rows] == [("a",), ("c",), ("e",)], result.rows


def test_a_month_comparison_runs_in_both_programs():
    # "How many transfers were signed in August?" (2026-10-02): the month of each date, read from its
    # ISO text by the SQL program and from the date by the Python program.
    from engine.sql_ast import DatePart

    signed = ColumnRef("transfers", "signed", SQLType.DATE)
    query = SelectQuery((SelectItem(Aggregate("COUNT", Star()), "transfers"),), "transfers",
                        where=Comparison(DatePart("month", signed), "=", Literal(8, SQLType.INTEGER)))
    schema = [{"table": "transfers", "name": "hospital", "affinity": "TEXT", "values": ["Mayo", "Charite", "Toronto"]},
              {"table": "transfers", "name": "signed", "affinity": "TEXT", "is_date": True,
               "values": ["2026-08-04", "2026-07-13", "2026-09-15"]}]
    plan = lower_select_query("august", query, schema, ())
    result = _execute_fixture(plan, [
        "CREATE TABLE conversation.transfers (hospital TEXT, signed DATE)",
        "INSERT INTO conversation.transfers VALUES ('Mayo', '2026-08-04'), ('Charite', '2026-07-13'), "
        "('Toronto', '2026-09-15'), ('Cleveland', '2025-08-11')",
    ], estimated_rows=4)
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert [tuple(row.values()) for row in result.rows] == [(2,)], result.rows
    # The filter sheet's label names the month it compares; it read "where signed = 8" in the Chrome gate.
    labels = {view["logical_name"]: view["label"] for view in result.record()["views"]}
    assert labels["filtered"] == "where month(signed) = 8", labels
    # "How many transfers were signed in Q3?": a yearless quarter is a range of months, in both programs.
    from engine.sql_ast import BooleanExpr

    month = DatePart("month", signed)
    quarter = SelectQuery((SelectItem(Aggregate("COUNT", Star()), "transfers"),), "transfers",
                          where=BooleanExpr("AND", (Comparison(month, ">=", Literal(7, SQLType.INTEGER)),
                                                    Comparison(month, "<=", Literal(9, SQLType.INTEGER)))))
    result = _execute_fixture(lower_select_query("third_quarter", quarter, schema, ()), [
        "CREATE TABLE conversation.transfers (hospital TEXT, signed DATE)",
        "INSERT INTO conversation.transfers VALUES ('Mayo', '2026-08-04'), ('Charite', '2026-07-13'), "
        "('Toronto', '2026-09-15'), ('Oslo', '2026-10-02'), ('Lyon', '2026-06-30')",
    ], estimated_rows=5)
    assert result.mode.value == "verify"
    assert [tuple(row.values()) for row in result.rows] == [(3,)], result.rows
    labels = {view["logical_name"]: view["label"] for view in result.record()["views"]}
    assert labels["filtered"] == "where month(signed) >= 7 and month(signed) <= 9", labels


def test_a_number_written_as_text_compares_as_that_number_in_both_programs():
    # "Find the names of goods that receive a rating of 10." (Spider calibration, 2026-10-27): the readers kept the
    # sentence's period, so rating was compared with '10.'. SQLite's integer affinity reads it as 10 and the SQL
    # program kept two goods; the Python program compared 10 with the text '10.' and kept none.
    rating = ColumnRef("review", "rating", SQLType.INTEGER)
    query = SelectQuery((SelectItem(ColumnRef("review", "title", SQLType.TEXT)),), "review",
                        where=Comparison(rating, "=", Literal("10.")))
    schema = [{"table": "review", "name": "title", "affinity": "TEXT", "values": ["orange", "cup", "comb"]},
              {"table": "review", "name": "rating", "affinity": "INTEGER", "values": [10, 10, 7]}]
    plan = lower_select_query("rated_ten", query, schema, ())
    statements = ["CREATE TABLE conversation.review (title TEXT, rating INTEGER)",
                  "INSERT INTO conversation.review VALUES ('orange', 10), ('cup', 10), ('comb', 7)"]
    result = _execute_fixture(plan, statements)
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert sorted(tuple(row.values()) for row in result.rows) == [("cup",), ("orange",)], result.rows
    # Text that is no number stays text: the column compares with it as SQLite compares them.
    words = SelectQuery((SelectItem(ColumnRef("review", "title", SQLType.TEXT)),), "review",
                        where=Comparison(rating, "=", Literal("ten")))
    result = _execute_fixture(lower_select_query("rated_words", words, schema, ()), statements)
    assert result.mode.value == "verify" and not result.rows, result.rows


def test_a_span_comparison_runs_in_both_programs():
    # "how many users wanted neartail for greater than 6 months" (2026-10-05): the days from each subscription's
    # start to its end, or to the question's date while it runs, over a month of 30.4375 days, read from the
    # dates' ISO digits alike by the SQL program and the Python program.
    from engine.sql_ast import DateSpan

    started = ColumnRef("subscriptions", "started", SQLType.DATE)
    ended = ColumnRef("subscriptions", "ended", SQLType.DATE)
    schema = [{"table": "subscriptions", "name": "id", "affinity": "INTEGER", "values": [1, 2, 3, 4, 5]},
              {"table": "subscriptions", "name": "started", "affinity": "TEXT", "is_date": True,
               "values": ["2026-01-01", "2026-01-01 09:30", "2026-01-01", "2026-06-01", None]},
              {"table": "subscriptions", "name": "ended", "affinity": "TEXT", "is_date": True,
               "values": ["2026-08-01", "2026-07-02 18:00", None, "", "2026-12-01"]}]
    rows = [
        "CREATE TABLE conversation.subscriptions (id INTEGER, started DATE, ended DATE)",
        "INSERT INTO conversation.subscriptions VALUES "
        "(1, '2026-01-01', '2026-08-01'), "              # 212 days: 6.97 months
        "(2, '2026-01-01 09:30', '2026-07-02 18:00'), "  # 182 days: 5.98 months
        "(3, '2026-01-01', NULL), "                      # running: 277 days to 2026-10-05
        "(4, '2026-06-01', ''), "                        # running: 126 days
        "(5, NULL, '2026-12-01')",                       # no start: no span
    ]

    def count(name, span, operator, threshold):
        query = SelectQuery((SelectItem(Aggregate("COUNT", Star()), "subscriptions"),), "subscriptions",
                            where=Comparison(span, operator, Literal(threshold, SQLType.INTEGER)))
        result = _execute_fixture(lower_select_query(name, query, schema, ()), rows, estimated_rows=5)
        assert result.mode.value == "verify"                   # both programs ran and agreed
        labels = {view["logical_name"]: view["label"] for view in result.record()["views"]}
        return [tuple(row.values()) for row in result.rows], labels["filtered"]

    assert count("long", DateSpan(started, ended, "month", "2026-10-05"), ">", 6) == (
        [(2,)], "where months from started to ended or 2026-10-05 > 6")
    # Exactly 14 days is not more than two weeks, and is at least two.
    fortnight = DateSpan(started, ended, "week", "2026-01-15")
    rows[1:] = ["INSERT INTO conversation.subscriptions VALUES (1, '2026-01-01', '2026-01-15'), "
                "(2, '2026-01-01', '2026-01-14'), (3, '2026-01-01', NULL)"]
    assert count("over_fortnight", fortnight, ">", 2)[0] == [(0,)]
    assert count("fortnight", fortnight, ">=", 2)[0] == [(2,)]
    # Without an end column the span runs to the question's date: signed up more than a year ago.
    rows[1:] = ["INSERT INTO conversation.subscriptions VALUES (1, '2025-12-01', NULL), "   # 405 days
                "(2, '2026-02-01', '2026-03-01'), (3, '2026-01-09', NULL)"]                # 343, 366 days
    assert count("old", DateSpan(started, None, "year", "2027-01-10"), ">", 1) == (
        [(2,)], "where years from started to 2027-01-10 > 1")


def test_the_days_between_two_date_columns_of_a_row_run_in_both_programs():
    # "what is the average number of days between recorded date and published date" and "how many talks took more than
    # 104 days from recorded date to published date" (the generated sweep, 2026-12-23: none of 6 right, each marked
    # likely wrong): a row's days from one date column to another, a DateSpan of two columns until no date, the end's
    # Julian day number less the start's from each date's ISO digits (sql_ast.day_number_sql, operators.SPAN), so the
    # SQL program and the Python program agree and no engine's calendar decides; a time of day is dropped, as the day
    # of each is read. A figure of the rows' spans reads them as a column of its own first; a condition holds a span
    # against a stated number. A row with no day in either column has none, and an end before its start is below zero.
    # Contrast: the other way round is the same days below zero. Negative: no row kept, no figure.
    from engine.sql_ast import DateSpan

    opened = ColumnRef("tickets", "opened", SQLType.DATE)
    closed = ColumnRef("tickets", "closed", SQLType.DATE)
    team = ColumnRef("tickets", "team", SQLType.TEXT)
    schema = [{"table": "tickets", "name": "team", "affinity": "TEXT", "values": ["east", "west"]},
              {"table": "tickets", "name": "opened", "affinity": "TEXT", "is_date": True, "values": ["2024-01-01", "2023-12-25 08:30:00", None]},
              {"table": "tickets", "name": "closed", "affinity": "TEXT", "is_date": True, "values": ["2024-01-11", "2024-02-03", ""]}]
    rows = ["CREATE TABLE conversation.tickets (team TEXT, opened DATE, closed DATE)",
            "INSERT INTO conversation.tickets VALUES "
            "('east', '2024-01-01', '2024-01-11'), "           # 10 days
            "('west', '2024-02-27', '2024-03-02'), "           # 4: the leap day inside
            "('east', '2024-05-05', ''), "                     # no closing day: none
            "('west', NULL, '2024-06-01'), "                   # no opening day: none
            "('east', '2024-07-10', '2024-07-10'), "           # 0: one day twice
            "('west', '2024-09-20', '2024-09-15'), "           # -5: closed before it was opened
            "('east', '2023-12-25 08:30:00', '2024-02-03')"]   # 40: across the new year, its time of day dropped
    days, back = DateSpan(opened, closed, "day", None), DateSpan(closed, opened, "day", None)

    def figure(function, span, where=None):
        return SelectQuery((SelectItem(Aggregate(function, span), "value"),), "tickets", where=where)

    by_team = SelectQuery((SelectItem(team, "team"), SelectItem(Aggregate("MAX", days), "longest")), "tickets", group_by=(team,), order_by=(OrderTerm(team),))
    counted = lambda op, number, span=days: SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), "tickets", where=Comparison(span, op, Literal(number, SQLType.REAL)))  # noqa: E731
    for name, query, expected in (
            ("average", figure("AVG", days), [(Decimal("9.8"),)]),                 # 10 + 4 + 0 - 5 + 40 over five
            ("total", figure("SUM", days), [(Decimal(49),)]),
            ("longest", figure("MAX", days), [(Decimal(40),)]),
            ("shortest", figure("MIN", days), [(Decimal(-5),)]),
            ("back", figure("AVG", back), [(Decimal("-9.8"),)]),
            ("east", figure("AVG", days, Comparison(team, "=", Literal("east"))), [(Decimal(50) / Decimal(3),)]),
            ("north", figure("AVG", days, Comparison(team, "=", Literal("north"))), [(None,)]),
            ("by_team", by_team, [("east", Decimal(40)), ("west", Decimal(4))]),
            ("over_five", counted(">", 5.0), [(Decimal(2),)]),                    # 10 and 40
            ("at_most_four", counted("<=", 4.0), [(Decimal(3),)]),                # 4, 0 and -5
            ("same_day", counted("=", 0.0), [(Decimal(1),)]),
            ("back_five", counted(">=", 5.0, back), [(Decimal(1),)])):            # the -5, the other way round
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, rows, estimated_rows=7)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        served = [tuple(cell if cell is None or isinstance(cell, str) else Decimal(str(cell)) for cell in row.values()) for row in result.rows]
        if name == "average":     # each row's days a column of their own first, the sheet a person reads before the figure
            assert [view["op"] for view in result.record()["views"]] == ["convert", "group_agg"], result.record()["views"]
        if name == "east":
            assert abs(served[0][0] - expected[0][0]) < Decimal("1e-9"), (name, result.rows)
            continue
        assert served == expected, (name, result.rows)


def test_the_time_between_two_moments_of_a_row_runs_in_both_programs():
    # "how many trips took more than an hour" (100,000 for 148) and "what's the average trip in minutes" (2.05 for 13.37;
    # the natural questions over DataBench's training tables, 2026-12-24): a row's span between two of its date columns
    # read to the second (DateSpan.timed, plan.SpanValue.timed, operators.SPAN), in seconds, minutes or hours, the SQL
    # program and the Python program from the same ISO digits. By hand: 30.5 minutes over midnight, 90 minutes, 25 hours
    # over a leap day, and a row with no end. Contrast: the same columns by their days alone (1, 0 and 1), told in hours.
    # A median and a standard deviation of the spans run in both too. Negative: a span to a stated date is no timed one.
    from engine.deterministic.plan import SpanValue, ViewValue
    from engine.sql_ast import DateSpan

    began, ended = ColumnRef("trips", "began", SQLType.DATE), ColumnRef("trips", "ended", SQLType.DATE)
    zone = ColumnRef("trips", "zone", SQLType.TEXT)
    schema = [{"table": "trips", "name": "zone", "affinity": "TEXT", "values": ["n", "s"]},
              {"table": "trips", "name": "began", "affinity": "TEXT", "is_date": True, "values": ["2024-01-05 23:50:00", "2024-01-05 08:00:00"]},
              {"table": "trips", "name": "ended", "affinity": "TEXT", "is_date": True, "values": ["2024-01-06 00:20:30", None]}]
    rows = ["CREATE TABLE conversation.trips (zone TEXT, began TEXT, ended TEXT)",
            "INSERT INTO conversation.trips VALUES "
            "('n', '2024-01-05 23:50:00', '2024-01-06 00:20:30'), "
            "('s', '2024-01-05 08:00:00', '2024-01-05 09:30:00'), "
            "('s', '2024-02-28 10:00:00', '2024-02-29 11:00:00'), "
            "('n', '2024-01-07 10:00:00', NULL)"]
    minutes, hours, seconds = (DateSpan(began, ended, unit, None, timed=True) for unit in ("minute", "hour", "second"))
    figure = lambda function, span: SelectQuery((SelectItem(Aggregate(function, span), "value"),), "trips")     # noqa: E731
    counted = lambda op, number, span: SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), "trips", where=Comparison(span, op, Literal(number, SQLType.REAL)))  # noqa: E731
    by_zone = SelectQuery((SelectItem(zone, "zone"), SelectItem(Aggregate("AVG", minutes), "average")), "trips", group_by=(zone,), order_by=(OrderTerm(zone),))
    for name, query, expected in (
            ("average", figure("AVG", minutes), [((30.5 + 90 + 1500) / 3,)]),
            ("total", figure("SUM", seconds), [(1830 + 5400 + 90000,)]),
            ("longest", figure("MAX", hours), [(25,)]),
            ("median", figure("MEDIAN", minutes), [(90,)]),
            ("spread", figure("STDEV", hours), [(statistics.stdev([30.5 / 60, 1.5, 25]),)]),
            ("by_zone", by_zone, [("n", 30.5), ("s", 795)]),
            ("over_an_hour", counted(">", 1.0, hours), [(2,)]),
            ("under_an_hour", counted("<", 1.0, hours), [(1,)]),
            ("days_alone", counted(">", 1.0, DateSpan(began, ended, "hour", None)), [(2,)]),      # 24 hours, 0 and 24
            ("days_told", figure("SUM", DateSpan(began, ended, "hour", None)), [(48,)])):
        result = _execute_fixture(lower_select_query(name, query, schema, ()), rows, estimated_rows=4)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        served = [tuple(row.values()) for row in result.rows]
        assert len(served) == len(expected) and all((a == b) if isinstance(b, str) else abs(float(a) - b) < 1e-9 for got, want in zip(served, expected) for a, b in zip(got, want)), (name, served)
    for bad in (lambda: SpanValue(ViewValue("began"), ViewValue("ended"), "day", "2024-02-01", timed=True), lambda: SpanValue(ViewValue("began"), ViewValue("ended"), "minute", "2024-02-01")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a span to a stated date read to the second, or in a part of a day, was planned")


def test_a_total_by_month_groups_by_the_year_month_in_both_programs():
    # "total amount by month" was one ungrouped total (2026-10-02). The year-month of each date is the group key,
    # read from its ISO text by the SQL program and from the date by the Python program, and August 2025 and
    # August 2026 stay two rows. The months read in calendar order; "which month had the highest total" keeps
    # the top one.
    from engine.sql_ast import DatePart, OrderTerm

    month = DatePart("year_month", ColumnRef("orders", "date", SQLType.DATE))
    amount = Aggregate("SUM", ColumnRef("orders", "amount", SQLType.INTEGER))
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon"]},
              {"table": "orders", "name": "date", "affinity": "TEXT", "is_date": True,
               "values": ["2026-07-03", "2026-08-01"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [40, 60]}]
    rows = [
        "CREATE TABLE conversation.orders (city TEXT, date DATE, amount INTEGER)",
        "INSERT INTO conversation.orders VALUES ('Paris', '2026-07-03', 40), ('Lyon', '2026-07-15', 25), "
        "('Paris', '2026-08-01', 60), ('Nice', '2026-08-20', 30), ('Lyon', '2026-08-28', 45), "
        "('Nice', '2025-08-09', 67)",
    ]
    by_month = SelectQuery((SelectItem(month, "month"), SelectItem(amount)), "orders",
                           group_by=(month,), order_by=(OrderTerm(month),))
    result = _execute_fixture(lower_select_query("by_month", by_month, schema, ()), rows, estimated_rows=6)
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert [tuple(row.values()) for row in result.rows] == [("2025-08", 67), ("2026-07", 65), ("2026-08", 135)]
    top = SelectQuery((SelectItem(month, "month"), SelectItem(amount)), "orders", group_by=(month,),
                      order_by=(OrderTerm(amount, "DESC"),), limit=1)
    result = _execute_fixture(lower_select_query("top_month", top, schema, ()), rows, estimated_rows=6)
    assert result.mode.value == "verify"
    assert [tuple(row.values()) for row in result.rows] == [("2026-08", 135)], result.rows


def test_a_contained_text_runs_in_both_programs():
    # "the contestants whose names contain the substring 'Al'" (2026-10-02): LOWER(name) LIKE '%al%' reads the
    # same in SQLite, PostgreSQL and the Python program, where LIKE alone differs in case between the engines.
    from engine.sql_ast import Lower

    name = ColumnRef("contestants", "contestant_name", SQLType.TEXT)
    query = SelectQuery((SelectItem(name),), "contestants",
                        where=Comparison(Lower(name), "LIKE", Literal("%al%", SQLType.TEXT)),
                        order_by=(OrderTerm(name, "ASC"),))
    schema = [{"table": "contestants", "name": "contestant_name", "affinity": "TEXT",
               "values": ["Alana", "Bob", "Kendall", "Sal_ly"]}]
    result = _execute_fixture(lower_select_query("contained", query, schema, ()), [
        "CREATE TABLE conversation.contestants (contestant_name TEXT)",
        "INSERT INTO conversation.contestants VALUES ('Alana'), ('Bob'), ('Kendall'), ('Sal_ly')",
    ], estimated_rows=4)
    assert result.mode.value == "verify"                       # both programs ran and agreed
    assert [tuple(row.values()) for row in result.rows] == [("Alana",), ("Kendall",), ("Sal_ly",)], result.rows
    # Contrast with the month label: LOWER is how the programs compare, not the condition, so the label omits it.
    labels = {view["logical_name"]: view["label"] for view in result.record()["views"]}
    assert labels["filtered"] == "where contestant_name LIKE '%al%'", labels
    # "the contestants whose names do not contain 'Al'" (the generated sweep, 2026-12-23: a text that does not hold a
    # part had no form): NOT LIKE in both programs; an empty value is neither like nor unlike the part (the operator
    # below, and tests/test_program.py test_a_text_that_does_not_hold_a_part on a line with no text).
    unlike = SelectQuery((SelectItem(name),), "contestants",
                         where=Comparison(Lower(name), "NOT LIKE", Literal("%al%", SQLType.TEXT)),
                         order_by=(OrderTerm(name, "ASC"),))
    result = _execute_fixture(lower_select_query("not_contained", unlike, schema, ()), [
        "CREATE TABLE conversation.contestants (contestant_name TEXT)",
        "INSERT INTO conversation.contestants VALUES ('Alana'), ('Bob'), ('Kendall'), ('Sal_ly')",
    ], estimated_rows=4)
    assert result.mode.value == "verify"
    assert [tuple(row.values()) for row in result.rows] == [("Bob",)], result.rows
    from engine.deterministic.operators import NOT_LIKE
    assert NOT_LIKE("bob", "%al%") is True and NOT_LIKE("sal_ly", "%al%") is False and NOT_LIKE(None, "%al%") is None


def test_a_filter_on_a_scalar_subquery_reads_a_neighbouring_line_in_both_programs():
    # "who finished after Bo?" (WikiTableQuestions dev: 145 of 2,831 questions read the line after or before the one
    # a condition keeps, and none could run): the line number above the first kept line's, nearest first. The
    # subquery lowers as its own branch and the rows cross it, so both programs keep the same line.
    from engine.sql_ast import BooleanExpr, ScalarSubquery

    line = ColumnRef("results", "line", SQLType.INTEGER)
    name = ColumnRef("results", "name", SQLType.TEXT)
    schema = [{"table": "results", "name": "line", "affinity": "INTEGER", "values": [1, 2, 3, 4]},
              {"table": "results", "name": "name", "affinity": "TEXT", "values": ["Ada", "Bo", "Cy", "Di"]}]
    statements = [
        "CREATE TABLE conversation.results (line INTEGER, name TEXT)",
        "INSERT INTO conversation.results VALUES (1, 'Ada'), (2, 'Bo'), (3, 'Cy'), (4, 'Di')",
    ]

    def neighbour(who, after):
        anchor = SelectQuery((SelectItem(Aggregate("MIN" if after else "MAX", line), "value"),), "results",
                             where=Comparison(name, "=", Literal(who)))
        return SelectQuery((SelectItem(name, "value"),), "results",
                           where=BooleanExpr("AND", (Comparison(line, ">" if after else "<", ScalarSubquery(anchor)),
                                                     Comparison(name, "<>", Literal("")))),
                           order_by=(OrderTerm(line, "ASC" if after else "DESC"),), limit=1)

    for who, after, expected in (("Bo", True, [("Cy",)]), ("Bo", False, [("Ada",)]),
                                 ("Di", True, []),        # no line after the last
                                 ("Zed", True, [])):      # the condition keeps no line: the subquery is NULL
        result = _execute_fixture(lower_select_query("neighbour", neighbour(who, after), schema, ()), statements,
                                  estimated_rows=4)
        assert result.mode.value == "verify", result.mode   # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (who, after, result.rows)
    # Contrast: a filter with no subquery lowers as before, with no projected rows and no cross.
    plain = lower_select_query("plain", replace(neighbour("Bo", True), where=Comparison(name, "=", Literal("Bo"))),
                               schema, ())
    assert not any(isinstance(view, CrossView) for view in plain.views)
    assert [type(view).__name__ for view in plain.views][:2] == ["CombinedView", "FilteredView"]


def test_a_query_over_groups_counts_lists_and_places_them_in_both_programs():
    # "how many cities have more than one order", "which cities have more than one order", "where does Lyon rank among
    # cities by number of orders": a second stage over a grouped query's rows (a derived table), which one statement
    # over the lines cannot say and the lowering refused until 2026-12-23. The groups lower once; a filter comparing
    # with a value of the same groups reads their stage.
    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import BooleanExpr, ScalarSubquery, SubquerySource

    city = ColumnRef("orders", "city", SQLType.TEXT)
    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon", "Nice"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [10, 20, 5]}]
    statements = [
        "CREATE TABLE conversation.orders (city TEXT, amount INTEGER)",
        "INSERT INTO conversation.orders VALUES ('Paris', 10), ('Lyon', 20), ('Paris', 5), ('Nice', 7), ('Lyon', 1), "
        "('Paris', 2), ('Rome', 40), (NULL, 3)",
    ]
    counted = SelectQuery((SelectItem(city, "city"), SelectItem(Aggregate("COUNT", Star()), "figure")), "orders",
                          where=Comparison(city, "IS NOT", Literal(None)), group_by=(city,))
    summed = replace(counted, select=(SelectItem(city, "city"), SelectItem(Aggregate("SUM", amount), "figure")))
    key = ColumnRef("groups", "city", SQLType.TEXT)
    figure = ColumnRef("groups", "figure", SQLType.INTEGER)

    def kept(inner, operator, number):
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), SubquerySource(inner, "groups"),
                           where=Comparison(figure, operator, Literal(number)))

    def listed(inner, operator, number):
        return SelectQuery((SelectItem(key, "city"),), SubquerySource(inner, "groups"),
                           where=Comparison(figure, operator, Literal(number)),
                           order_by=(OrderTerm(figure, "DESC"), OrderTerm(key, "ASC")))

    def place(inner, named, operator=">"):
        other = ColumnRef("named", "city", SQLType.TEXT)
        anchor = SelectQuery((SelectItem(ColumnRef("named", "figure", SQLType.INTEGER), "value"),),
                             SubquerySource(inner, "named"), where=Comparison(other, "=", Literal(named)))
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), SubquerySource(inner, "groups"),
                           where=BooleanExpr("OR", (Comparison(figure, operator, ScalarSubquery(anchor)),
                                                    Comparison(key, "=", Literal(named)))))

    for name, query, expected in (
            ("repeated", kept(counted, ">", 1), [(2,)]),                 # Paris 3, Lyon 2; Nice and Rome once
            ("single", kept(counted, "=", 1), [(2,)]),                   # same profile, the other comparison
            ("none_kept", kept(counted, ">", 9), [(0,)]),                # no group passes: a count of none
            ("summed", kept(summed, ">=", 20), [(2,)]),                  # totals: Rome 40, Lyon 21; Paris 17, Nice 7
            ("listing", listed(counted, ">", 1), [("Paris",), ("Lyon",)]),            # the largest first
            ("listing_by_total", listed(summed, ">", 10), [("Rome",), ("Lyon",), ("Paris",)]),
            ("place_top", place(counted, "Paris"), [(1,)]),
            ("place_second", place(counted, "Lyon"), [(2,)]),
            ("place_tied", place(counted, "Rome"), [(3,)]),              # Nice and Rome tie third: two above, itself
            ("place_by_total", place(summed, "Paris"), [(3,)]),          # Rome 40, Lyon 21, then Paris 17
            ("place_from_below", place(summed, "Paris", "<"), [(2,)]),   # Nice 7, then Paris 17
            ("place_of_none", place(counted, "Oslo"), [(0,)])):          # no such group: no value, no group kept
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=8)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (name, result.rows)
    # The groups are one stage, read by the filter's own value too: one reduction of the lines, not two.
    plan = lower_select_query("place_once", place(counted, "Lyon"), schema, ())
    assert sum(1 for view in plan.views if isinstance(view, CombinedView)) == 1, [view.name for view in plan.views]
    # Contrast: a query over the lines themselves lowers as before, with no stage named for groups.
    plain = lower_select_query("plain", replace(counted, where=None), schema, ())
    assert not any("_groups_" in view.name for view in plain.views)
    # Negative: a derived table that is no grouped query, and an outer query that joins its groups to a table, stay refused.
    for bad in (SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),),
                            SubquerySource(SelectQuery((SelectItem(city, "city"),), "orders"), "groups")),
                replace(kept(counted, ">", 1), joins=(Join("orders", key, city),))):
        try:
            lower_select_query("refused", bad, schema, ())
        except UnsupportedDeterministicPlan:
            pass
        else:
            raise AssertionError("an unsupported query over a derived table lowered")


def test_a_count_of_a_date_columns_different_years_runs_in_both_programs():
    # "how many different years does the order date cover" (the generated sweep, 2026-12-23: answered with a figure for
    # each year): COUNT(DISTINCT year of the date), which the lowering refused ("only a scalar COUNT(DISTINCT column)").
    # The period is a column of its own first (a calculated stage), then its different values are counted, in both
    # programs; a missing date is in no year. Contrast: the different year-months, and the column's own different
    # values as before, with no calculated stage. Each city's own are counted ("who worked on every different day" counts
    # each name's days: a made-up register, 2026-12-25), another figure of the city's too, and rank them ("distinct
    # clients per rep", "which region has the most different clients": made-up orders, 2026-12-26); and so does one beside
    # another figure of all the lines ("how many different days were there, and what did they bring in"). Negative: a
    # distinct count of any other expression, one that keeps groups by a bound on it and a distinct total stay refused.
    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import DatePart

    day = ColumnRef("orders", "day", SQLType.DATE)
    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    city = ColumnRef("orders", "city", SQLType.TEXT)
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon", "Nice"]},
              {"table": "orders", "name": "day", "affinity": "TEXT", "is_date": True, "values": ["2024-12-05", "2025-03-20", "2025-12-27"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [10, 20, 5]}]
    statements = ["CREATE TABLE conversation.orders (city TEXT, day DATE, amount INTEGER)",
                  "INSERT INTO conversation.orders VALUES ('Paris', '2024-12-05', 10), ('Lyon', '2025-03-20', 20), ('Paris', '2025-12-27', 5), "
                  "('Lyon', '2025-03-02', 7), ('Lyon', '2023-01-01', 1), ('Nice', NULL, 3), ('Nice', '2025-03-20', 3)"]

    def counted(operand, where=None):
        return SelectQuery((SelectItem(Aggregate("COUNT", operand, distinct=True), "value"),), "orders", where=where)

    def of_each_city(operand, *more, **shape):
        return SelectQuery((SelectItem(city, "city"), SelectItem(Aggregate("COUNT", operand, distinct=True), "value"), *more), "orders", group_by=(city,), **shape)

    for name, query, expected, calculated in (
            ("years", counted(DatePart("year", day)), [(3,)], True),                                             # 2023, 2024, 2025
            ("months", counted(DatePart("year_month", day)), [(4,)], True),                                      # 2025-03 three times
            ("lyon_years", counted(DatePart("year", day), Comparison(city, "=", Literal("Lyon"))), [(2,)], True),
            ("no_years", counted(DatePart("year", day), Comparison(city, "=", Literal("Oslo"))), [(0,)], True),
            ("days", counted(day), [(5,)], False),                                                               # the column's own values, as before
            ("city_days", of_each_city(day), [("Lyon", 3), ("Nice", 1), ("Paris", 2)], False),
            ("city_years", of_each_city(DatePart("year", day)), [("Lyon", 2), ("Nice", 1), ("Paris", 2)], True),
            ("city_days_total", of_each_city(day, SelectItem(Aggregate("SUM", amount), "total")), [("Lyon", 3, 28), ("Nice", 1, 6), ("Paris", 2, 15)], False),
            ("days_and_total", SelectQuery((SelectItem(Aggregate("COUNT", day, distinct=True), "value"), SelectItem(Aggregate("SUM", amount), "total")), "orders"), [(5, 49)], False),
            ("most_days", of_each_city(day, order_by=(OrderTerm(Aggregate("COUNT", day, distinct=True), "DESC"),), limit=1), [("Lyon", 3)], False)):
        plan = lower_select_query(name, query, schema, ())
        assert any(isinstance(view, CalculatedView) for view in plan.views) == calculated, (name, [view.name for view in plan.views])
        result = _execute_fixture(plan, statements, estimated_rows=7)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert sorted(tuple(row.values()) for row in result.rows) == expected, (name, result.rows)
    figure = Aggregate("COUNT", day, distinct=True)
    for bad in (counted(BinaryExpr(amount, "+", amount)), counted(DatePart("year", BinaryExpr(amount, "+", amount))),
                of_each_city(day, having=Comparison(figure, ">", Literal(1))),
                SelectQuery((SelectItem(Aggregate("SUM", DatePart("year", day), distinct=True), "value"),), "orders")):
        try:
            lower_select_query("refused", bad, schema, ())
        except (UnsupportedDeterministicPlan, TypeError, ValueError):
            continue
        raise AssertionError("a distinct count the lowering does not carry lowered")


def test_the_pairs_two_keys_make_are_counted_and_ranked_in_both_programs():
    # "how many different combinations of sex and chest pain type are there", "which pair of sex and chest pain type
    # has the most patients" (the generated sweep, 2026-12-23): the groups two keys make, a line with either missing in
    # none, as a derived table whose lines are counted; and the same groups ordered by their figure, every tied top
    # pair kept or a stated number of them, a tie then broken by the two keys. Contrast: one key's groups counted.
    # Negative: a derived table that is no grouped query stays refused.
    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import SubquerySource, and_predicates, validate_query

    sex = ColumnRef("patients", "sex", SQLType.TEXT)
    pain = ColumnRef("patients", "pain", SQLType.TEXT)
    age = ColumnRef("patients", "age", SQLType.INTEGER)
    schema = [{"table": "patients", "name": "sex", "affinity": "TEXT", "values": ["m", "f"]},
              {"table": "patients", "name": "pain", "affinity": "TEXT", "values": ["asy", "nap", "ata"]},
              {"table": "patients", "name": "age", "affinity": "INTEGER", "values": [40, 50]}]
    statements = ["CREATE TABLE conversation.patients (sex TEXT, pain TEXT, age INTEGER)",
                  "INSERT INTO conversation.patients VALUES ('m', 'asy', 40), ('m', 'asy', 50), ('f', 'asy', 60), ('f', 'nap', 30), ('m', 'nap', 45), "
                  "('m', NULL, 33), (NULL, 'ata', 61), ('f', 'nap', 52), ('m', 'asy', 47)"]
    held = and_predicates((Comparison(sex, "IS NOT", Literal(None)), Comparison(pain, "IS NOT", Literal(None))))
    lines = Aggregate("COUNT", Star())

    def groups(keys, where=held):
        select = tuple(SelectItem(key, name) for key, name in zip(keys, ("key", "key_2"))) + (SelectItem(lines, "figure"),)
        return SelectQuery(select, "patients", where=where, group_by=keys)

    def top(direction, limit=1, with_ties=True, broken=()):
        select = (SelectItem(sex, "key"), SelectItem(pain, "key_2"), SelectItem(lines, "value"))
        return SelectQuery(select, "patients", where=held, group_by=(sex, pain), order_by=(OrderTerm(lines, direction), *broken), limit=limit, with_ties=with_ties)

    counted = SelectQuery((SelectItem(lines, "value"),), SubquerySource(groups((sex, pain)), "groups"))
    young = SelectQuery((SelectItem(lines, "value"),), SubquerySource(groups((sex, pain), and_predicates((held, Comparison(age, "<", Literal(45))))), "groups"))
    one_key = SelectQuery((SelectItem(lines, "value"),), SubquerySource(groups((pain,), Comparison(pain, "IS NOT", Literal(None))), "groups"))
    two = top("DESC", limit=2, with_ties=False, broken=(OrderTerm(sex), OrderTerm(pain)))
    for name, query, expected in (
            ("pairs_counted", counted, [(4,)]),                                     # m and f with asy and nap
            ("young_pairs", young, [(2,)]),                                         # (m, asy) and (f, nap); the line with no pain in none
            ("one_key", one_key, [(3,)]),                                           # asy, nap and ata
            ("top_pair", top("DESC"), [("m", "asy", 3)]),
            ("fewest_pairs", top("ASC"), [("f", "asy", 1), ("m", "nap", 1)]),     # both tied pairs
            ("two_pairs", two, [("m", "asy", 3), ("f", "nap", 2)])):
        validate_query(query)
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=9)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert sorted(tuple(row.values()) for row in result.rows) == sorted(expected), (name, result.rows)
        if name == "two_pairs":     # the order stated: the figure, then the keys
            assert [tuple(row.values()) for row in result.rows] == expected, result.rows
    listing = SelectQuery((SelectItem(sex, "key"),), "patients", where=held)
    try:
        lower_select_query("no_groups", SelectQuery((SelectItem(lines, "value"),), SubquerySource(listing, "groups")), schema, ())
    except UnsupportedDeterministicPlan:
        return
    raise AssertionError("a derived table of plain lines was lowered")


def test_a_limit_inside_each_group_runs_in_both_programs():
    # "the latest order of each customer", "the two largest orders of each customer", "the best-selling product of every
    # region" (2026-12-25): a limit, its ties and its offset held inside each group the leading ORDER BY terms make
    # (SelectQuery.within, SortedView.within), as a window function partitioned by them. Contrast: the same query with
    # no groups keeps the first over all the rows. Negative: groups no selected term makes, or no limit, are refused.
    from dataclasses import replace

    from engine.sql_ast import ASTValidationError, render_query, validate_query

    order, customer, region, product = (ColumnRef("orders", name, SQLType.TEXT) for name in ("order_id", "customer", "region", "product"))
    day, amount = ColumnRef("orders", "day", SQLType.DATE), ColumnRef("orders", "amount", SQLType.REAL)
    schema = [{"table": "orders", "name": name, "affinity": kind} for name, kind in
              (("order_id", "TEXT"), ("customer", "TEXT"), ("region", "TEXT"), ("product", "TEXT"), ("day", "DATE"), ("amount", "REAL"))]
    statements = ["CREATE TABLE conversation.orders (order_id TEXT, customer TEXT, region TEXT, product TEXT, day TEXT, amount REAL)",
                  "INSERT INTO conversation.orders VALUES ('o1', 'bo', 'north', 'tea', '2026-03-01', 10), ('o2', 'ann', 'north', 'milk', '2026-01-05', 40), "
                  "('o3', 'ann', 'south', 'tea', '2026-04-09', 25), ('o4', 'bo', 'north', 'tea', '2026-03-01', 70), ('o5', 'cy', 'south', 'milk', '2026-02-02', 5), "
                  "('o6', 'ann', 'north', 'tea', '2026-02-02', 40), ('o7', NULL, 'south', 'tea', '2026-05-05', 900), ('o8', 'bo', 'south', 'milk', '2025-12-31', 15)"]
    held = Comparison(customer, "IS NOT", Literal(None))
    figure = Aggregate("SUM", amount)
    lines = lambda *ranked, select=(customer, order, amount), **rest: SelectQuery(     # noqa: E731
        tuple(SelectItem(item, item.name) for item in select), "orders", where=held, order_by=(OrderTerm(customer), *ranked), within=1, **rest)
    latest = lines(OrderTerm(day, "DESC"), select=(customer, order, day), limit=1, with_ties=True)
    largest = lines(OrderTerm(amount, "DESC"), OrderTerm(order), limit=2)
    second = lines(OrderTerm(amount, "DESC"), OrderTerm(order), limit=1, offset=1)
    different = lines(OrderTerm(amount, "DESC"), select=(customer, amount), limit=1, offset=1, distinct=True)
    sold = SelectQuery((SelectItem(region, "region"), SelectItem(product, "product"), SelectItem(figure, "total")), "orders", group_by=(region, product),
                       order_by=(OrderTerm(region), OrderTerm(figure, "DESC")), limit=1, with_ties=True, within=1)
    for name, query, expected in (
            ("latest", latest, [("ann", "o3", "2026-04-09"), ("bo", "o1", "2026-03-01"), ("bo", "o4", "2026-03-01"), ("cy", "o5", "2026-02-02")]),     # bo's two orders of the day both kept
            ("two_largest", largest, [("ann", "o2", 40), ("ann", "o6", 40), ("bo", "o4", 70), ("bo", "o8", 15), ("cy", "o5", 5)]),                      # cy has one
            ("second", second, [("ann", "o6", 40), ("bo", "o8", 15)]),
            ("second_different", different, [("ann", 25), ("bo", 15)]),                                                                              # ann's two of 40 are one figure
            ("best_product", sold, [("north", "tea", 120), ("south", "tea", 925)]),
            ("over_all", replace(largest, order_by=largest.order_by[1:], within=0), [("bo", "o4", 70), ("ann", "o2", 40)])):
        validate_query(query)
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=8)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (name, result.rows)
        assert plan.views[-1].within == query.within
        assert _typed_rows(query, statements) == expected, (name, _typed_rows(query, statements))
    unselected = replace(largest, select=largest.select[1:])
    for bad in (replace(largest, limit=None), replace(largest, within=3), replace(largest, within=-1), unselected, replace(largest, distinct=True, order_by=largest.order_by[:2])):
        try:
            render_query(bad)
        except ASTValidationError:
            continue
        raise AssertionError(f"a limit inside groups must refuse what makes none: {bad}")
    sort = lower_select_query("two_largest", largest, schema, ()).views[-1]
    for changed in ({"within": 4}, {"within": 1, "limit": None}, {"within": 1, "ties_on": 1}):
        try:
            replace(sort, **changed)
        except ValueError:
            continue
        raise AssertionError(f"a sort must refuse groups with nothing to rank inside them: {changed}")


def _typed_rows(query, statements) -> list[tuple]:
    """The rows of a query rendered from its typed tree, in both dialects, which must agree."""
    from engine.sql_ast import render_query

    engine = _sqlite_engine()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS conversation")
            for statement in statements:
                connection.exec_driver_sql(statement)
            plain, exact = ([tuple(row) for row in connection.exec_driver_sql(render_query(query, dialect=dialect))] for dialect in ("standard", "sqlite_decimal"))
    finally:
        engine.dispose()
    assert [tuple(map(str, row)) for row in plain] == [tuple(str(float(cell)) if name in ("amount", "total") else str(cell) for cell, name in zip(row, _names(query))) for row in exact], (plain, exact)
    return plain


def _names(query) -> list[str]:
    return [item.alias for item in query.select]


def test_a_bound_that_is_a_multiple_or_standard_deviations_of_a_figure_runs_in_both_programs():
    # "how many passengers have an age more than twice the average", "how many patients have an age of at least half
    # the highest age", "for how many passengers is the age at least double the fare", "how many patients have an age
    # more than two standard deviations above the average" (the generated sweep, 2026-12-23: 1 of 20 right): a filter
    # against a number times a scalar subquery's figure, against a number times another column on the line, and
    # against one scalar subquery's average plus or minus a number times another's sample standard deviation, and
    # between the average less and plus a share of it ("within 10% of the average"), as
    # engine/program/lowering.py writes CompareOwn and CompareColumns with a factor or deviations. Each subquery lowers
    # as its own branch crossed with the rows, and the bound is a typed arithmetic value both programs compute in
    # Decimal, so they agree line by line. A line with no age, or no fare, passes no bound. Contrast: the figure itself
    # keeps other lines.
    from engine.sql_ast import BooleanExpr, ScalarSubquery
    age = ColumnRef("people", "age", SQLType.INTEGER)
    fare = ColumnRef("people", "fare", SQLType.REAL)
    name = ColumnRef("people", "name", SQLType.TEXT)
    schema = [{"table": "people", "name": "name", "affinity": "TEXT", "values": ["ann", "bob"]},
              {"table": "people", "name": "age", "affinity": "INTEGER", "values": [30, 10, 40, 0, 20]},
              {"table": "people", "name": "fare", "affinity": "REAL", "values": ["15", "5", "10", "0"]}]
    # the ages 30 10 40 0 20: their average 20, their highest 40, their sample deviation the root of 250 (15.81)
    statements = ["CREATE TABLE conversation.people (name TEXT, age INTEGER, fare NUMERIC)",
                  "INSERT INTO conversation.people VALUES ('ann', 30, 15), ('bob', NULL, 5), ('cy', 10, NULL), ('ed', 40, 10), ('flo', 0, 0), ('gus', 20, 15)"]

    def figure(function):
        return ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, age), "value"),), "people"))

    def counted(where):
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), "people", where=where)

    def times(number, value):
        return BinaryExpr(Literal(float(number)), "*", value)

    for title, query, expected in (
            ("twice_average", counted(Comparison(age, ">=", times(2, figure("AVG")))), [(Decimal(1),)]),          # 40: Ed's, at it
            ("above_twice_average", counted(Comparison(age, ">", times(2, figure("AVG")))), [(Decimal(0),)]),
            ("half_highest", counted(Comparison(age, ">=", times(0.5, figure("MAX")))), [(Decimal(3),)]),       # 20: 30, 40 and 20
            ("average", counted(Comparison(age, ">=", figure("AVG"))), [(Decimal(3),)]),                         # the figure itself
            ("double_fare", counted(Comparison(age, ">=", times(2, fare))), [(Decimal(3),)]),                   # Ann at it, Ed, Flo's 0
            ("above_double_fare", counted(Comparison(age, ">", times(2, fare))), [(Decimal(1),)]),
            ("deviation_above", counted(Comparison(age, ">", BinaryExpr(figure("AVG"), "+", times(1, figure("STDEV"))))), [(Decimal(1),)]),     # 35.81: 40
            ("deviation_below", counted(Comparison(age, "<=", BinaryExpr(figure("AVG"), "-", times(1, figure("STDEV"))))), [(Decimal(1),)]),    # 4.19: 0
            ("two_deviations_above", counted(Comparison(age, ">", BinaryExpr(figure("AVG"), "+", times(2, figure("STDEV"))))), [(Decimal(0),)]),
            # within 50% of the average of 20: from 10 to 30 whichever end is lower, both kept: Ann's 30, Cy's 10 and Gus's 20
            ("within_half", counted(BooleanExpr("OR", tuple(BooleanExpr("AND", (Comparison(age, ">=", low), Comparison(age, "<=", high))) for low, high in (
                (BinaryExpr(figure("AVG"), "-", times(0.5, figure("AVG"))), BinaryExpr(figure("AVG"), "+", times(0.5, figure("AVG")))),
                (BinaryExpr(figure("AVG"), "+", times(0.5, figure("AVG"))), BinaryExpr(figure("AVG"), "-", times(0.5, figure("AVG")))))))), [(Decimal(3),)]),
            ("listed_double_fare", SelectQuery((SelectItem(name, "name"),), "people", where=Comparison(age, ">=", times(2, fare))), [("ann",), ("ed",), ("flo",)])):
        plan = lower_select_query(title, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=6)
        assert result.mode.value == "verify", (title, result.mode)       # both programs ran and agreed
        served = [tuple(cell if cell is None or isinstance(cell, str) else Decimal(str(cell)) for cell in row.values()) for row in result.rows]
        assert served == expected, (title, result.rows)
    # each program states the bound as the arithmetic it is: the number times the subquery's figure
    plan = lower_select_query("twice_average", counted(Comparison(age, ">=", times(2, figure("AVG")))), schema, ())
    source = PythonEmitter().emit(plan)
    assert "GE(row.people__age, MULTIPLY(Decimal('2.0'), row.anchor_1))" in source.files[source.entrypoint], source.files[source.entrypoint]
    assert """decimal_cmp("people__age", decimal_mul('2', "anchor_1")) >= 0""" in SQLEmitter().emit(plan).source


def test_a_percentile_and_a_correlation_run_in_both_programs():
    # "what is the 90th percentile of ladder score", "what is the correlation between pregnancies and glucose" (the
    # generated sweep, 2026-12-23: 34 of 35 percentiles answered with the column's average, none of 31 correlations
    # right): the two aggregates of two arguments, PERCENTILE(column, level) and CORREL(column, column), a typed
    # second argument of the plan's aggregate (AggregateValue.second) that both programs compute through
    # engine/numeric.py (decimal_percentile, decimal_correlation), so they agree to the last place. A percentile is
    # the number at position level x (count - 1) of the column's numbers in their order, and between two positions the
    # lower one and that fraction of the step up; a correlation is Pearson's over the rows that hold both numbers.
    # Contrast: the 50th percentile is the median, and a filter moves each figure. Negative: no row, one pair, or a
    # column of one number gives no figure; a second argument on another aggregate, none on these two, a level that
    # is no fraction and a text column are refused.
    score = ColumnRef("scores", "score", SQLType.INTEGER)
    bonus = ColumnRef("scores", "bonus", SQLType.REAL)
    flat = ColumnRef("scores", "flat", SQLType.INTEGER)
    team = ColumnRef("scores", "team", SQLType.TEXT)
    schema = [{"table": "scores", "name": "team", "affinity": "TEXT", "values": ["east", "west"]},
              {"table": "scores", "name": "score", "affinity": "INTEGER", "values": [1, 2, 3, 4, 6]},
              {"table": "scores", "name": "bonus", "affinity": "REAL", "values": ["1.5", "3.5", "2.5", "4.5", "9.5"]},
              {"table": "scores", "name": "flat", "affinity": "INTEGER", "values": [7]}]
    # a line with no score is in no percentile of it, and a line missing either number is in no pair
    statements = ["CREATE TABLE conversation.scores (team TEXT, score INTEGER, bonus NUMERIC, flat INTEGER)",
                  "INSERT INTO conversation.scores VALUES ('east', 1, 1.5, 7), ('east', 2, 3.5, 7), ('east', 3, 2.5, 7), ('west', 4, 4.5, 7), "
                  "('west', NULL, 9.5, 7), ('west', 6, NULL, 7)"]

    def percentile(column, level, where=None):
        return SelectQuery((SelectItem(Aggregate("PERCENTILE", column, second=Literal(level, SQLType.REAL)), "value"),), "scores", where=where)

    def correlation(first, second, where=None):
        return SelectQuery((SelectItem(Aggregate("CORREL", first, second=second), "value"),), "scores", where=where)

    def of(name):
        return Comparison(team, "=", Literal(name))

    median = SelectQuery((SelectItem(Aggregate("MEDIAN", score), "value"),), "scores")
    by_team = SelectQuery((SelectItem(team, "team"), SelectItem(Aggregate("PERCENTILE", score, second=Literal(0.5, SQLType.REAL)), "middle"),
                           SelectItem(Aggregate("CORREL", score, second=bonus), "together")), "scores", group_by=(team,))
    for name, query, expected in (
            ("p90", percentile(score, 0.9), [(Decimal("5.2"),)]),               # 1 2 3 4 6: position 3.6, 4 + 0.6 x (6 - 4)
            ("p50", percentile(score, 0.5), [(Decimal(3),)]),                   # position 2: the 3
            ("median", median, [(Decimal(3),)]),
            ("p25_bonus", percentile(bonus, 0.25), [(Decimal("2.5"),)]),        # 1.5 2.5 3.5 4.5 9.5: position 1
            ("p90_bonus", percentile(bonus, 0.9), [(Decimal("7.5"),)]),         # position 3.6: 4.5 + 0.6 x (9.5 - 4.5)
            ("p90_east", percentile(score, 0.9, of("east")), [(Decimal("2.8"),)]),      # 1 2 3: position 1.8, 2 + 0.8 x 1
            ("p90_north", percentile(score, 0.9, of("north")), [(None,)]),
            # (1, 1.5) (2, 3.5) (3, 2.5) (4, 4.5): the scores' spread 5, the bonuses' 5, what they share 4; 4 / 5
            ("together", correlation(score, bonus), [(Decimal("0.8"),)]),
            ("together_east", correlation(score, bonus, of("east")), [(Decimal("0.5"),)]),      # spreads 2 and 2, shared 1
            ("together_west", correlation(score, bonus, of("west")), [(None,)]),              # one line holds both
            ("flat", correlation(score, flat), [(None,)]),                                    # a column of one number
            ("by_team", by_team, [("east", Decimal(2), Decimal("0.5")), ("west", Decimal(5), None)])):      # west: 4 6, halfway
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=6)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        served = [tuple(cell if cell is None or isinstance(cell, str) else Decimal(str(cell)) for cell in row.values()) for row in result.rows]
        assert served == expected, (name, result.rows)
    # each program names the operation and its second argument
    plan = lower_select_query("p90", percentile(score, 0.9), schema, ())
    python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
    source = python.files[python.entrypoint]
    assert "value=PERCENTILE(result.value, row.scores.score)," in source and "value=FINALIZE_PERCENTILE(result.value, Decimal('0.9'))," in source, source
    assert "from engine.deterministic.operators import FINALIZE_PERCENTILE, PERCENTILE, SeriesState, View" in source
    assert """SELECT decimal_percentile("scores__score", '0.9') AS """ in sql, sql
    plan = lower_select_query("together", correlation(score, bonus), schema, ())
    python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
    source = python.files[python.entrypoint]
    assert "value=CORREL(result.value, row.scores.score, row.scores.bonus)," in source and "value=FINALIZE_CORREL(result.value)," in source, source
    assert "from engine.deterministic.operators import CORREL, FINALIZE_CORREL, PairSeriesState, View" in source
    assert 'SELECT decimal_correl("scores__score", "scores__bonus") AS ' in sql, sql
    refused = (lambda: AggregateValue("value", "MEDIAN", ColumnValue("scores", "score"), second=LiteralValue(Decimal("0.9"))),
               lambda: AggregateValue("value", "PERCENTILE", ColumnValue("scores", "score")),
               lambda: AggregateValue("value", "PERCENTILE", ColumnValue("scores", "score"), second=LiteralValue(Decimal(1))),
               lambda: AggregateValue("value", "PERCENTILE", ColumnValue("scores", "score"), second=ColumnValue("scores", "bonus")),
               lambda: AggregateValue("value", "CORREL", ColumnValue("scores", "score")),
               lambda: AggregateValue("value", "CORREL", ColumnValue("scores", "score"), second=LiteralValue(Decimal("0.9"))),
               lambda: lower_select_query("text", correlation(score, team), schema, ()),
               lambda: lower_select_query("text", percentile(team, 0.9), schema, ()))
    for build in refused:
        try:
            build()
        except (ValueError, TypeError):
            continue
        raise AssertionError("an aggregate of two arguments that states no one figure was accepted")


def test_a_product_of_two_columns_and_a_weighted_average_run_in_both_programs():
    # "what is the sum of age times resting bp across all patients" and "what is the average age weighted by resting bp"
    # (the generated sweep, 2026-12-23: none of 7 right): the plan's row arithmetic, each line's two numbers
    # multiplied (MULTIPLY, decimal_mul) where both are numbers, then added; and its calc of two aggregates, that total
    # over the weights added where the figure is a number (DIVIDE, decimal_div). Nothing new to the plan: both programs
    # run each through the program's own lowering and agree with the typed query, line by line and to the last place.
    # Contrast: a condition moves each figure. Negative: weights adding to 0, or no number in the figure, give no average.
    from engine.program.catalog import Catalog
    from engine.program.execute import run, run_dual
    from engine.program.language import Agg, Calc, Col, Equals, IsNumber, RowArithmetic
    from engine.program.lowering import to_plan
    from engine.program.names import AVG, MAX, OVER, SUM, TIMES
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json

    rows = [["Item", "Region", "Price", "Units"], ["pen", "North", 2.0, 10], ["ink", "North", 5.0, None], ["pad", "South", 3.0, 4],
            ["cap", "South", "tbd", 6], ["bag", "North", 9.0, 0], ["box", "South", 6.0, 5]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    tables = RequestTables(catalog)
    t = catalog.tables[0].id
    item, region, price, units = (Col(t, position) for position in range(4))

    def product(function, *where):
        return Agg(function, RowArithmetic(price, TIMES, units), t, where)

    def weighted(*where):
        return Calc(product(SUM, *where), OVER, Agg(SUM, units, t, (*where, IsNumber(price))))

    assert all(line.role == "record" for line in catalog.tables[0].lines), "every line a record: none read as a subtotal of those above"
    north = Equals(region, "north")
    for name, program, expected in (("total", product(SUM), 62.0), ("total_north", product(SUM, north), 20.0), ("average", product(AVG), 15.5),
                                    ("highest", product(MAX), 30.0), ("weighted", weighted(), 62 / 19), ("weighted_north", weighted(north), 2.0),
                                    ("weighted_bag", weighted(Equals(item, "bag")), None), ("weighted_cap", weighted(Equals(item, "cap")), None)):
        typed, dual = run(program, tables).rows, run_dual(program, tables).rows     # run_dual: both programs ran and agreed
        if expected is None:
            assert typed == dual == (), (name, typed, dual)
            continue
        assert len(typed) == len(dual) == 1 and abs(float(dual[0][0]) - expected) < 1e-12 and abs(float(typed[0][0]) - expected) < 1e-12, (name, typed, dual)
    # each program names the operation: the line's product, and the weighted average's division of the two totals
    plan = to_plan(weighted(), catalog, "weighted")
    python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
    source = python.files[python.entrypoint]
    assert "aggregate_operand_1=MULTIPLY(row.t0.c2_n, row.t0.c3_n)," in source and "calculated=DIVIDE(row.value_1, row.value_2)," in source, source
    assert 'decimal_mul("_t0__c2_n", "_t0__c3_n")' in sql and 'decimal_div("value_1", "value_2")' in sql, sql
    assert '("_t0__c2_n" IS NOT NULL AND "_t0__c3_n" IS NOT NULL)' in sql and 'AND "_t0__c2_n" IS NOT NULL);' in sql, "both numbers for the product; a number in the figure for its weight"


def test_the_highest_groups_figure_against_the_lowests_runs_in_both_programs():
    # "what is the difference between the highest and the lowest average unit price across branch values" (the generated
    # sweep, 2026-12-23: none of 13 such questions right): each group's figure, the groups a stage of their own, their
    # highest and their lowest reduced over them (MAX, decimal_max; MIN, decimal_min), each end a branch, and the calc of
    # the two (SUBTRACT, decimal_sub; DIVIDE, decimal_div). Nothing new to the plan: both programs run each through the
    # program's own lowering and agree with the typed query, to the last place. Contrast: a condition moves both ends, a
    # count reads no measure. Negative: no line kept, or a lowest of 0 under a ratio, gives no answer.
    from engine.program.catalog import Catalog
    from engine.program.execute import run, run_dual
    from engine.program.language import Calc, Col, Compare, Equals, Rank
    from engine.program.lowering import to_plan
    from engine.program.names import AVG, COUNT, ENTITY_GROUP, GT, HIGHEST, LOWEST, MINUS, OVER, SUM
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json

    # A's 10 and 20, B's 5 and 7, C's text, D's 0, and the blank Branch's 50, in no group
    rows = [["Branch", "Price", "City"], ["A", 10.0, "x"], ["A", 20.0, "y"], ["B", 5.0, "x"], ["B", 7.0, "y"], ["C", "tbd", "y"], ["", 50.0, "x"], ["D", 0.0, "x"]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    tables = RequestTables(catalog)
    t = catalog.tables[0].id
    branch, price, city = (Col(t, position) for position in range(3))

    def gap(function, measure, op=MINUS, *where):
        high = Rank(ENTITY_GROUP, t, HIGHEST, where, measure, key=branch, function=function, figure=True)
        return Calc(high, op, replace(high, direction=LOWEST))

    for name, program, expected in (("average", gap(AVG, price), 15.0), ("total", gap(SUM, price), 30.0), ("count", gap(COUNT, None), 1.0),
                                    ("count_ratio", gap(COUNT, None, OVER), 2.0), ("average_y", gap(AVG, price, MINUS, Equals(city, "y")), 13.0),
                                    ("ratio_y", gap(AVG, price, OVER, Equals(city, "y")), 20 / 7), ("count_x", gap(COUNT, None, MINUS, Equals(city, "x")), 0.0),
                                    ("ratio_of_none", gap(AVG, price, OVER), None), ("none_kept", gap(SUM, price, MINUS, Compare(price, GT, 100.0)), None)):
        typed, dual = run(program, tables).rows, run_dual(program, tables).rows     # run_dual: both programs ran and agreed
        if expected is None:
            assert typed == dual == (), (name, typed, dual)
            continue
        assert len(typed) == len(dual) == 1 and abs(float(dual[0][0]) - expected) < 1e-12 and abs(float(typed[0][0]) - expected) < 1e-12, (name, typed, dual)
    # each program names the operation: the groups' highest and lowest, each over the groups' own stage, and their calc
    for op, python_op, sql_op in ((MINUS, "SUBTRACT", "decimal_sub"), (OVER, "DIVIDE", "decimal_div")):
        plan = to_plan(gap(AVG, price, op), catalog, "gap")
        python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
        source = python.files[python.entrypoint]
        assert "value=MAX(result.value, row.value)," in source and "value=MIN(result.value, row.value)," in source, source
        assert f"calculated={python_op}(row.value_1, row.value_2)," in source, source
        assert 'decimal_max("value")' in sql and 'decimal_min("value")' in sql and f'{sql_op}("value_1", "value_2")' in sql, sql
        assert sum(1 for view in plan.views if view.name.endswith("_groups_total")) == 2, [view.name for view in plan.views]


def test_the_sheets_own_columns_and_their_blank_cells_run_in_both_programs():
    # "how many columns does the sheet have" was answered with the number of lines, and "which column has the most
    # missing values" with the column of the highest total (the generated sweep, 2026-12-23: none of 47 right, and 3
    # of 29): the sheet's own columns, one row each of the columns view, counted by their names (COUNT), and the blank
    # cells of its own columns on the data lines, one row each of the blanks view, counted column by column (COUNT_STAR),
    # the most first and every tied column kept (ties_on, RANK), as a peer rank is. Nothing new to the plan: both
    # programs run each through the program's own lowering and agree with the typed query. Contrast: City and Age tie
    # at 2 and both stand; Score's split part is no column of the sheet. Negative: of a sheet with no blank, no column.
    from engine.program.catalog import Catalog
    from engine.program.execute import run, run_dual
    from engine.program.language import Agg, Rank
    from engine.program.lowering import to_plan
    from engine.program.names import COLUMN_COUNT, ENTITY_PEER
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json

    rows = [["Name", "City", "Age", "Score", "Fare"], ["Ann", "Paris", 30.0, "3-1", 7.25], ["Bo", "", 41.0, "2-2", 8.05], ["Cy", "Lyon", None, "0-1", 9.5],
            ["Di", "Nice", 25.0, "1", None], ["Ed", "", None, "4", 7.0]]
    def catalog_of(sheet):
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": sheet}]})))

    catalog = catalog_of(rows)
    assert [column.name for column in catalog.tables[0].columns if column.col < 0] == ["Score #1"], "Score's part: in the catalog, no column of the sheet"
    for held, columns, blanks in ((catalog, ((5,),), (("Age", 2), ("City", 2))), (catalog_of([["Name", "Fare"], ["a", 1.0], ["b", 2.0]]), ((2,),), ())):
        tables = RequestTables(held)
        t = held.tables[0].id
        for program, expected in ((Agg(COLUMN_COUNT, None, t), columns), (Rank(ENTITY_PEER, t, blanks=True), blanks)):
            typed, dual = run(program, tables).rows, run_dual(program, tables).rows     # run_dual: both programs ran and agreed
            assert typed == dual == expected, (program, typed, dual)
    # each program names the operation: the columns counted by their names, the blank cells counted and ranked
    t = catalog.tables[0].id
    plan = to_plan(Agg(COLUMN_COUNT, None, t), catalog, "sheet")
    python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
    assert "value=COUNT(result.value, row.t0_columns.name)," in python.files[python.entrypoint] and 'COUNT("_t0_columns___name")' in sql, sql
    plan = to_plan(Rank(ENTITY_PEER, t, blanks=True), catalog, "sheet")
    python, sql = PythonEmitter().emit(plan), SQLEmitter().emit(plan).source
    source = python.files[python.entrypoint]
    assert "value=COUNT_STAR(result.value)," in source and "ties_on=1," in source and "EQ(row.t0_blanks.role, 'record')" in source, source
    assert 'RANK() OVER (ORDER BY "value" COLLATE decimal DESC NULLS LAST)' in sql and "\"_t0_blanks___role\" = 'record'" in sql, sql


def test_lines_in_a_date_columns_latest_year_run_in_both_programs():
    # "how many reviews have a published date in the last year of the data" (the generated sweep, 2026-12-23): the
    # lines whose date's year is the latest the column holds, year of the date = (SELECT MAX(year of the date)). The
    # figure's branch makes the year a column of its own first and takes its latest; the lines cross with it and the
    # filter compares each line's year with it, in both programs. Contrast: the earliest year-month, a text ('2023-01')
    # both programs order alike, and the latest year among kept lines only. Negative: a total or an average of a date
    # part stays refused.
    from engine.sql_ast import ASTValidationError, DatePart, ScalarSubquery, and_predicates, validate_query

    day = ColumnRef("orders", "day", SQLType.DATE)
    city = ColumnRef("orders", "city", SQLType.TEXT)
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon", "Nice"]},
              {"table": "orders", "name": "day", "affinity": "TEXT", "is_date": True, "values": ["2024-12-05", "2025-03-20", "2025-12-27"]}]
    statements = ["CREATE TABLE conversation.orders (city TEXT, day DATE)",
                  "INSERT INTO conversation.orders VALUES ('Paris', '2024-12-05'), ('Lyon', '2025-03-20'), ('Paris', '2025-12-27'), "
                  "('Lyon', '2025-03-02'), ('Lyon', '2023-01-01'), ('Nice', NULL), ('Nice', '2025-12-20')"]

    def kept(part, function, also=None, among=None):
        period = DatePart(part, day)
        end = ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, period), "value"),), "orders", where=among))
        where = Comparison(period, "=", end)
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), "orders", where=where if also is None else and_predicates((where, also)))

    lyon = Comparison(city, "=", Literal("Lyon"))
    for name, query, expected in (
            ("latest_year", kept("year", "MAX"), [(4,)]),                       # 2025: four lines; the missing date in none
            ("earliest_year", kept("year", "MIN"), [(1,)]),                     # 2023
            ("latest_month", kept("year_month", "MAX"), [(2,)]),                # 2025-12
            ("earliest_month", kept("year_month", "MIN"), [(1,)]),              # 2023-01
            ("latest_year_lyon", kept("year", "MAX", also=lyon), [(2,)]),       # the whole column's latest year, of Lyon's lines
            ("lyons_earliest", kept("year", "MIN", among=lyon), [(1,)])):       # the earliest year among Lyon's lines: 2023
        validate_query(query)
        plan = lower_select_query(name, query, schema, ())
        assert sum(1 for view in plan.views if isinstance(view, CalculatedView)) == 1, (name, [view.name for view in plan.views])
        result = _execute_fixture(plan, statements, estimated_rows=7)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (name, result.rows)
    for function in ("SUM", "AVG"):
        try:
            validate_query(kept("year", function))
        except ASTValidationError:
            continue
        raise AssertionError("a total or an average of a date part validated")


def test_a_figure_of_the_few_highest_or_lowest_numbers_runs_in_both_programs():
    # "what is the total of the three highest age values" (the generated sweep, 2026-12-23: answered with a list of the
    # three lines): the lines holding the measure's own highest or lowest numbers are one filter at the last number
    # taken (engine/program/lowering.py _number_cut), above it or, where lines tie at it, at it as far as the last tied
    # line taken; so the SQL program and the Python program run one filter and one figure and no plan operation is new.
    # A tie at the cut, a blank and a text cell, a condition and fewer numbers than the count, each alike in both
    # programs (every stage compared) and alike with the typed query.
    from sqlalchemy.pool import StaticPool

    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program.catalog import Catalog
    from engine.program.execute import prepare, run
    from engine.program.language import Agg, Col, Equals, Taken
    from engine.program.lowering import to_plan, to_query
    from engine.program.names import AVG, HIGHEST, LOWEST, SUM
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sql_ast import render_query

    rows = [["Name", "Class", "Age", "Fare"], ["Ann", "first", 77, 30], ["Bo", "second", 76, 12], ["Cy", "first", 77, "n/a"], ["Di", "third", "", 8],
            ["Ed", "first", 76, 44], ["Flo", "second", 40, ""], ["Gus", "first", 20, 9.5]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    tables = RequestTables(catalog)
    t = catalog.tables[0].id
    klass, age, fare = Col(t, 1), Col(t, 2), Col(t, 3)
    for program, expected, cut in (
            (Agg(SUM, age, t, (), taken=Taken(HIGHEST, 3)), Decimal(230), " OR "),               # 77 77 and Bo's 76, the first as listed
            (Agg(SUM, age, t, (), taken=Taken(HIGHEST, 4)), Decimal(306), ">= 76.0"),           # both 76s: no tied line left out
            (Agg(SUM, age, t, (), taken=Taken(LOWEST, 3)), Decimal(136), " OR "),                # 20 40 and Bo's 76
            (Agg(SUM, fare, t, (), taken=Taken(HIGHEST, 9)), Decimal("103.5"), "IS NOT NULL"),   # every number: "n/a" and the blank none
            (Agg(AVG, fare, t, (Equals(klass, "first"),), taken=Taken(LOWEST, 2)), Decimal("19.75"), "<= 30.0")):     # first class: 9.5 and 30
        prepare(program, tables)
        shared = SharedConnection(tables.connection)
        engine = create_engine("sqlite+pysqlite://", creator=lambda shared=shared: shared, poolclass=StaticPool)
        plan = to_plan(program, catalog, "taken")
        result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet").run(engine, mode=ExecutionMode.VERIFY, estimated_rows=7)
        assert result.mode.value == "verify", (program, result.mode)       # both programs ran and agreed, stage by stage
        assert [Decimal(str(value)) for row in result.rows for value in row.values()] == [expected], (program, result.rows)
        assert Decimal(str(run(program, tables).rows[0][0])) == expected, "the typed query alike"
        assert cut in render_query(to_query(program, catalog)), render_query(to_query(program, catalog))


def test_a_figure_of_the_lines_another_columns_values_take_runs_in_both_programs():
    # "what is the average tmin of the 10 days with the latest fecha" (the generated sweep over DataBench's training
    # tables, 2026-12-23: answered with the average of tmin where fecha holds "10"): the lines holding another column's
    # highest or lowest values are one filter at the last value taken (engine/program/lowering.py _order_cut), a number
    # or a day beyond it or, where lines tie at it, at it as far as the last tied line taken, and in a column of times
    # those of that day taken each by its place; so the SQL program and the Python program run one filter and one
    # figure and no plan operation is new. A tie at the cut, a blank order cell, a blank and a text cell among the lines
    # taken, a condition, fewer lines than the count and the latest lines of one day taken by their times, each alike in
    # both programs (every stage compared) and alike with the typed query.
    from sqlalchemy.pool import StaticPool

    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program.catalog import Catalog
    from engine.program.execute import prepare, run
    from engine.program.language import Agg, Col, Equals, Taken
    from engine.program.lowering import to_plan, to_query
    from engine.program.names import AVG, HIGHEST, LOWEST, SUM
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sql_ast import render_query

    rows = [["Name", "Day", "Score", "Age", "Team", "Pickup"],
            ["A", "2026-01-05", 10, 30, "x", "2023-01-07 08:59:26+00:00"], ["B", "2026-01-09", 20, 41, "y", "2023-01-07 08:59:03+00:00"],
            ["C", "2026-01-09", "", 41, "x", "2023-01-07 08:59:16+00:00"], ["D", "", 40, 25, "x", "2023-01-06 23:59:59+00:00"],
            ["E", "2026-01-07", "n/a", 52, "y", "2023-01-07"], ["F", "2026-01-09", 60, 19, "x", "2023-01-07 00:00:00+00:00"],
            ["G", "2026-01-02", 70, "", "y", ""]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    tables = RequestTables(catalog)
    t = catalog.tables[0].id
    day, score, age, team, pickup = Col(t, 1), Col(t, 2), Col(t, 3), Col(t, 4), Col(t, 5)
    for program, expected, cut in (
            (Agg(AVG, score, t, (), taken=Taken(HIGHEST, 2, day)), Decimal(20), '_line" <= 2'),         # B and C of the three on Jan 9, the first as listed; C's blank skipped
            (Agg(SUM, score, t, (), taken=Taken(HIGHEST, 4, day)), Decimal(80), ">= '2026-01-07'"),     # B C F and E's "n/a": no tied line left out
            (Agg(AVG, score, t, (), taken=Taken(LOWEST, 2, day)), Decimal(40), "<= '2026-01-05'"),      # G's 70 and A's 10
            (Agg(SUM, score, t, (), taken=Taken(HIGHEST, 9, day)), Decimal(160), "IS NOT NULL"),        # every line holding a day: D's 40 none
            (Agg(AVG, score, t, (), taken=Taken(HIGHEST, 2, age)), Decimal(20), '_line" <= 1'),         # E's 52 ("n/a") and B's 41, not C's
            (Agg(SUM, score, t, (Equals(team, "x"),), taken=Taken(LOWEST, 3, age)), Decimal(110), "<= 30.0"),     # team x: F 19, D 25, A 30
            (Agg(SUM, age, t, (), taken=Taken(HIGHEST, 2, pickup)), Decimal(71), '_line" = 0 OR'),     # 08:59:26 and 08:59:16 of one day, by their times
            (Agg(AVG, score, t, (), taken=Taken(LOWEST, 3, pickup)), Decimal(50), '_line" = 4 OR')):   # Jan 6, then E's day alone and F's midnight
        prepare(program, tables)
        shared = SharedConnection(tables.connection)
        engine = create_engine("sqlite+pysqlite://", creator=lambda shared=shared: shared, poolclass=StaticPool)
        plan = to_plan(program, catalog, "taken")
        result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet").run(engine, mode=ExecutionMode.VERIFY, estimated_rows=7)
        assert result.mode.value == "verify", (program, result.mode)       # both programs ran and agreed, stage by stage
        assert [Decimal(str(value)) for row in result.rows for value in row.values()] == [expected], (program, result.rows)
        assert Decimal(str(run(program, tables).rows[0][0])) == expected, "the typed query alike"
        assert cut in render_query(to_query(program, catalog)), render_query(to_query(program, catalog))


def test_two_parts_of_one_text_and_a_lists_number_of_items_run_in_both_programs():
    # "how many job postings have a job title containing both analyst and associate", "how many talks have en but not
    # es among their available lang", "how many talks have more than one item in available lang" and "how many articles
    # have nothing in keywords" (the generated sweep, 2026-12-23): two parts of one column's folded text both held, or
    # the first held and the second not, are the two tests the single parts lower to under AND
    # (engine/program/lowering.py, language.Both), and a list's number of items is the store's count of them compared
    # with a number (CompareLength), as the program lowering writes them. Both programs run each and agree. Contrast:
    # either of the two parts (OR) keeps more lines. A blank cell is NULL: LIKE and NOT LIKE pass neither, and it has no
    # number of items.
    from engine.sql_ast import BooleanExpr

    title, langs = ColumnRef("talks", "title_fold", SQLType.TEXT), ColumnRef("talks", "langs_fold", SQLType.TEXT)
    items, views = ColumnRef("talks", "langs_items", SQLType.REAL), ColumnRef("talks", "views", SQLType.REAL)
    schema = [{"table": "talks", "name": "title_fold", "affinity": "TEXT", "values": ["senior analyst", "associate analyst", "clerk"]},
              {"table": "talks", "name": "langs_fold", "affinity": "TEXT", "values": ["['en', 'es']", "['en']", "[]"]},
              {"table": "talks", "name": "langs_items", "affinity": "REAL", "values": [2.0, 1.0, 0.0]},
              {"table": "talks", "name": "views", "affinity": "REAL", "values": [10.0, 20.0, 30.0]}]
    statements = ["CREATE TABLE conversation.talks (title_fold TEXT, langs_fold TEXT, langs_items REAL, views REAL)",
                  "INSERT INTO conversation.talks VALUES ('senior analyst', '[''en'', ''es'', ''fr'']', 3, 10), ('associate analyst', '[''en'']', 1, 20), "
                  "('analyst and associate lead', '[''es'', ''en'']', 2, 30), ('associate', '[]', 0, 40), ('clerk', '[''fr'']', 1, 50), "
                  "(NULL, '[''en'', ''fr'']', 2, 60), ('data analyst, associate level', NULL, NULL, 70)"]

    def like(column, part, negated=False):
        return Comparison(column, "NOT LIKE" if negated else "LIKE", Literal(f"%{part}%", SQLType.TEXT))

    def counted(where):
        return SelectQuery((SelectItem(Aggregate("COUNT", Star()), "value"),), "talks", where=where)

    analyst_and_associate = BooleanExpr("AND", (like(title, "analyst"), like(title, "associate")))
    for name, query, expected in (
            ("both_parts", counted(analyst_and_associate), [(3,)]),
            ("both_items", counted(BooleanExpr("AND", (like(langs, "en"), like(langs, "es")))), [(2,)]),                 # ['en', 'es', 'fr'], ['es', 'en']
            ("one_without_the_other", counted(BooleanExpr("AND", (like(langs, "en"), like(langs, "es", negated=True)))), [(2,)]),     # ['en'], ['en', 'fr']
            ("the_other_way_round", counted(BooleanExpr("AND", (like(langs, "es"), like(langs, "en", negated=True)))), [(0,)]),
            ("either_part", counted(BooleanExpr("OR", (like(title, "analyst"), like(title, "associate")))), [(5,)]),         # contrast: either keeps more
            ("total_where_both", SelectQuery((SelectItem(Aggregate("SUM", views), "value"),), "talks", where=analyst_and_associate), [(120.0,)]),
            ("titles_where_both", SelectQuery((SelectItem(title),), "talks", where=analyst_and_associate, order_by=(OrderTerm(title, "ASC"),)),
             [("analyst and associate lead",), ("associate analyst",), ("data analyst, associate level",)]),
            ("more_than_one_item", counted(Comparison(items, ">", Literal(1.0))), [(3,)]),
            ("no_item", counted(Comparison(items, "=", Literal(0.0))), [(1,)])):         # the cell written "[]"; the blank cell has none
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=7)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(row.values()) for row in result.rows] == expected, (name, result.rows)


def test_the_days_between_two_days_a_calculation_reads_run_in_both_programs():
    # "how many days are there between the earliest and the latest order" (the generated sweep, 2026-12-23: answered
    # with the number of different days): day less day, as a spreadsheet subtracts two dates. Each day is a scalar
    # subquery and a branch of the one plan; the calculation is the span between the two branches' days, by the day
    # number both programs compute alike, and until no other date. Contrast: the span the other way round is the same
    # days below zero, and a kept pair spans its own lines, a leap day inside counted. Negative: no line kept is no
    # day and so no days between, in both programs; a span from a line's column to a scalar subquery's day, a span
    # between scalar subqueries that runs until a date, and one of a number are refused.
    from engine.deterministic import lower_calculation
    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import ASTValidationError, DateSpan, ScalarSubquery, and_predicates, validate_query

    day = ColumnRef("orders", "day", SQLType.DATE)
    city = ColumnRef("orders", "city", SQLType.TEXT)
    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    schema = [{"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon", "Nice"]},
              {"table": "orders", "name": "day", "affinity": "TEXT", "is_date": True, "values": ["2024-12-05", "2025-03-20", "2025-12-27"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [10, 20, 5]}]
    statements = ["CREATE TABLE conversation.orders (city TEXT, day DATE, amount INTEGER)",
                  "INSERT INTO conversation.orders VALUES ('Paris', '2024-12-05', 10), ('Lyon', '2025-03-20', 20), ('Paris', '2025-12-27', 5), "
                  "('Lyon', '2024-02-28', 7), ('Lyon', '2024-03-01', 1), ('Nice', NULL, 3)",
                  "CREATE TABLE conversation.one (one INTEGER)", "INSERT INTO conversation.one VALUES (1)"]

    def end(function, kept=None, of=day):
        dated = Comparison(day, "IS NOT", Literal(None))
        return ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, of), "value"),), "orders", where=dated if kept is None else and_predicates((dated, kept))))

    def between(start, finish, until=None):
        return SelectQuery((SelectItem(DateSpan(start, finish, "day", until), "value"),), "one")

    lyon, oslo = Comparison(city, "=", Literal("Lyon")), Comparison(city, "=", Literal("Oslo"))
    for name, query, expected in (
            ("all", between(end("MIN"), end("MAX")), [(668,)]),                       # 2024-02-28 to 2025-12-27
            ("back", between(end("MAX"), end("MIN")), [(-668,)]),                     # the same days below zero
            ("lyon", between(end("MIN", lyon), end("MAX", lyon)), [(386,)]),          # 2024-02-28 to 2025-03-20
            ("one_day", between(end("MIN"), end("MIN")), [(0,)]),                     # a day to itself
            ("none", between(end("MIN", oslo), end("MAX", oslo)), [(None,)])):        # no line kept: no day, no days between
        validate_query(query)
        plan = lower_calculation(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=6)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        assert [tuple(None if value is None else int(value) for value in row.values()) for row in result.rows] == expected, (name, result.rows)
    plan = lower_calculation("all", between(end("MIN"), end("MAX")), schema, ())
    assert [type(view).__name__ for view in plan.views][-3:] == ["CrossView", "CalculatedView", "ProjectedView"], [view.name for view in plan.views]
    for bad in (between(day, end("MAX")), between(end("MIN"), None), between(end("MIN"), end("MAX"), "2026-01-01"), between(end("MIN", of=amount), end("MAX", of=amount))):
        try:
            validate_query(bad)
        except ASTValidationError:
            pass
        else:
            raise AssertionError("a span that is neither a line's nor between two scalar days validated")
    for bad in (between(day, end("MAX")), between(end("MIN"), None)):
        try:
            lower_calculation("refused", bad, schema, ())
        except (UnsupportedDeterministicPlan, ValueError, TypeError):
            pass
        else:
            raise AssertionError("a calculation's span of one scalar day lowered")


def test_the_time_between_two_moments_a_calculation_reads_runs_in_both_programs_in_any_unit():
    # "how many hours between the first call and the last" (2026-12-25: the third list offered days alone, or minutes
    # added up): moment less moment, to the second, over a unit's seconds, each moment a scalar subquery and a branch of
    # the one plan; a span told by the day drops the times first; its size and its rounding are worked out over it.
    # Contrast: the same two ends the other way round, below zero and its size above. Negative: a span to the second
    # that runs until a stated day, and one between a line's column and a scalar moment, are refused.
    from engine.deterministic import lower_calculation
    from engine.sql_ast import Abs, ASTValidationError, DateSpan, Rounded, ScalarSubquery, and_predicates, validate_query

    called, caller = ColumnRef("calls", "called", SQLType.DATE), ColumnRef("calls", "caller", SQLType.TEXT)
    schema = [{"table": "calls", "name": "caller", "affinity": "TEXT", "values": ["Ann", "Bob"]},
              {"table": "calls", "name": "called", "affinity": "TEXT", "is_date": True, "values": ["2024-02-28 22:30:00", "2024-03-01 08:15:30"]}]
    statements = ["CREATE TABLE conversation.calls (caller TEXT, called DATE)",
                  "INSERT INTO conversation.calls VALUES ('Ann', '2024-02-28 22:30:00'), ('Bob', '2024-03-01 08:15:30'), ('Ann', '2024-02-29 00:00:00'), ('Bob', NULL)",
                  "CREATE TABLE conversation.one (one INTEGER)", "INSERT INTO conversation.one VALUES (1)"]

    def end(function, *kept):
        return ScalarSubquery(SelectQuery((SelectItem(Aggregate(function, called), "value"),), "calls", where=and_predicates((Comparison(called, "IS NOT", Literal(None)), *kept))))

    def span(start, finish, unit, timed=True, until=None):
        return DateSpan(start, finish, unit, until, timed=timed)

    ann, cy = Comparison(caller, "=", Literal("Ann")), Comparison(caller, "=", Literal("Cy"))
    first, last = end("MIN"), end("MAX")
    seconds = Decimal(33 * 3600 + 45 * 60 + 30)      # from 22:30:00 on 28 February to 08:15:30 on 1 March, a leap day between
    for name, expression, expected in (
            ("seconds", span(first, last, "second"), seconds), ("minutes", span(first, last, "minute"), seconds / 60), ("hours", span(first, last, "hour"), seconds / 3600),
            ("days", span(first, last, "day"), seconds / 86400), ("weeks", span(first, last, "week"), seconds / 604800),
            ("hours_by_the_day", span(first, last, "hour", timed=False), Decimal(48)), ("weeks_by_the_day", span(first, last, "week", timed=False), Decimal(2) / 7),
            ("back", span(last, first, "hour"), -seconds / 3600), ("size", Abs(span(last, first, "hour")), seconds / 3600), ("rounded", Rounded(span(first, last, "hour"), 1), Decimal("33.8")),
            ("kept", span(end("MIN", ann), end("MAX", ann), "hour"), Decimal("1.5")), ("none", span(end("MIN", cy), end("MAX", cy), "hour"), None)):
        query = SelectQuery((SelectItem(expression, "value"),), "one")
        validate_query(query)
        result = _execute_fixture(lower_calculation(name, query, schema, ()), statements, estimated_rows=4)
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        figure = next(iter(result.rows[0].values()))
        assert (figure is None) if expected is None else abs(Decimal(str(figure)) - expected) < Decimal("1e-9"), (name, figure, expected)
    for bad in (span(first, last, "hour", until="2024-03-05"), span(called, last, "hour"), span(first, None, "hour"), span(first, last, "score")):
        try:
            validate_query(SelectQuery((SelectItem(bad, "value"),), "one"))
        except ASTValidationError:
            pass
        else:
            raise AssertionError(f"a span between no two scalar moments validated: {bad}")


def test_a_share_of_the_whole_runs_in_both_programs():
    # "what share of the total amount comes from Paris?" (2026-10-02): the kept rows' total, crossed with
    # the total of every row and divided, in both programs. The fractions are exact in binary, as SQLite's
    # REAL arithmetic computes them; production divides PostgreSQL NUMERIC.
    from engine.sql_ast import Abs, ScalarSubquery, share_of

    amount = ColumnRef("orders", "amount", SQLType.INTEGER)
    city = ColumnRef("orders", "city", SQLType.TEXT)
    total = Aggregate("SUM", amount)
    schema = [{"table": "orders", "name": "order_id", "affinity": "INTEGER", "values": [1, 2, 3]},
              {"table": "orders", "name": "city", "affinity": "TEXT", "values": ["Paris", "Lyon", "Paris"]},
              {"table": "orders", "name": "amount", "affinity": "INTEGER", "values": [100, 300, 100]}]
    statements = ["CREATE TABLE conversation.orders (order_id INTEGER, city TEXT, amount INTEGER)",
                  "INSERT INTO conversation.orders VALUES (1, 'Paris', 100), (2, 'Lyon', 300), (3, 'Paris', 100)"]
    filtered = SelectQuery((SelectItem(Aggregate("SUM", amount)),), "orders",
                           where=Comparison(city, "=", Literal("Paris", SQLType.TEXT)))
    paris = replace(filtered, select=(SelectItem(share_of(total, filtered), "share"),))
    plan = lower_select_query("paris_share", paris, schema, ())
    assert [type(view).__name__ for view in plan.views][-4:] == [
        "ReducedView", "CrossView", "CalculatedView", "ProjectedView"]
    result = _execute_fixture(plan, statements)
    assert result.mode.value == "verify"
    assert [Decimal(str(row["share"])) for row in result.rows] == [Decimal("0.4")], result.rows
    grouped = SelectQuery((SelectItem(city), SelectItem(total)), "orders", group_by=(city,))
    by_city = replace(grouped, select=(SelectItem(city), SelectItem(share_of(total, grouped), "share")))
    result = _execute_fixture(lower_select_query("city_share", by_city, schema, ()), statements)
    assert result.mode.value == "verify"
    assert sorted((row["city"], Decimal(str(row["share"]))) for row in result.rows) == [
        ("Lyon", Decimal("0.6")), ("Paris", Decimal("0.4"))], result.rows
    # beside a figure of other lines: the orders above the average one, 300 of all 500, and by how much they fall short of
    # 1,000 (refused until 2026-12-29: "a share or a size beside a filter on a scalar subquery")
    average = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", amount)),), "orders"))
    above = replace(filtered, where=Comparison(amount, ">", average))
    for name, figure, expected in (("share_above", share_of(total, above), Decimal("0.6")), ("size_above", Abs(Aggregate("SUM", BinaryExpr(amount, "-", Literal(1000)))), Decimal(700))):
        result = _execute_fixture(lower_select_query(name, replace(above, select=(SelectItem(figure, "value"),)), schema, ()), statements)
        assert result.mode.value == "verify" and [Decimal(str(row["value"])) for row in result.rows] == [expected], (name, result.mode, result.rows)
    # A one-output share is stated as a percentage ("0.3" answered "What percentage of orders are from
    # Lyon?", Chrome gate 2026-10-02); the filtered total it divides is not a share, nor is a grouped one.
    from engine.sql_ast import share_output

    assert share_output(paris)
    assert not share_output(filtered) and not share_output(by_city)


def test_the_different_values_each_group_holds_run_in_both_programs():
    # "How many different customers ordered in each region": a grouped COUNT(DISTINCT column), which the lowering refused
    # until 2026-12-25 ("only a scalar COUNT(DISTINCT column) is supported"), so the question was answered with the one
    # count of all customers. Beside another figure, ranked with ties, and as what groups are kept by.
    import sqlite3
    from contextlib import closing

    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import SubquerySource, render_query, validate_query

    region = ColumnRef("orders", "region", SQLType.TEXT)
    customer = ColumnRef("orders", "customer", SQLType.TEXT)
    line = ColumnRef("orders", "line", SQLType.INTEGER)
    rows = [("North", "ann"), ("South", "bo"), ("North", "cy"), ("North", "ann"), ("East", None), ("South", "bo"), ("West", "di"), ("West", "ann")]
    schema = [{"table": "orders", "name": "line", "affinity": "INTEGER", "values": list(range(len(rows)))},
              {"table": "orders", "name": "region", "affinity": "TEXT", "values": [row[0] for row in rows]},
              {"table": "orders", "name": "customer", "affinity": "TEXT", "values": [row[1] for row in rows]}]
    said = ", ".join(f"({at}, '{row[0]}', {'NULL' if row[1] is None else repr(row[1])})" for at, row in enumerate(rows))
    statements = ["CREATE TABLE conversation.orders (line INTEGER PRIMARY KEY, region TEXT, customer TEXT)", f"INSERT INTO conversation.orders VALUES {said}"]
    different = Aggregate("COUNT", customer, distinct=True)
    first = OrderTerm(Aggregate("MIN", line))

    def by_region(*figures, order=(first,), **more):
        return SelectQuery((SelectItem(region, "region"), *(SelectItem(figure, f"value_{at}") for at, figure in enumerate(figures))), "orders", group_by=(region,), order_by=order, **more)

    groups = SubquerySource(SelectQuery((SelectItem(region, "key"), SelectItem(different, "figure")), "orders", group_by=(region,)), "groups")
    kept = SelectQuery((SelectItem(Aggregate("COUNT", ColumnRef("groups", "key", SQLType.TEXT), distinct=True), "value"),), groups, where=Comparison(ColumnRef("groups", "figure", SQLType.REAL), ">", Literal(1.0)))
    for name, query, expected in (
            ("each", by_region(different), [("North", 2), ("South", 1), ("East", 0), ("West", 2)]),       # a group whose lines hold none has 0 of them
            ("beside", by_region(different, Aggregate("COUNT", Star())), [("North", 2, 3), ("South", 1, 2), ("East", 0, 1), ("West", 2, 2)]),
            ("most", by_region(different, order=(OrderTerm(different, "DESC"),), limit=1, with_ties=True), [("North", 2), ("West", 2)]),
            ("fewest", by_region(different, order=(OrderTerm(different), OrderTerm(region)), limit=1), [("East", 0)]),
            ("kept", kept, [(2,)])):
        validate_query(query)
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=len(rows))
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        got = [tuple(row[item.alias] for item in query.select) for row in result.rows]
        with closing(sqlite3.connect(":memory:")) as connection:
            for statement in statements:
                connection.execute(statement.replace("conversation.", ""))
            typed = connection.execute(render_query(query)).fetchall()
        for shown in (got, typed):
            assert [tuple(cell if isinstance(cell, str) else float(cell) for cell in row) for row in shown] == [tuple(cell if isinstance(cell, str) else float(cell) for cell in row) for row in expected], (name, shown)
    # still refused: a kept group's different values beside a HAVING of them, which no program asks
    try:
        lower_select_query("having", by_region(different, having=Comparison(different, ">", Literal(1))), schema, ())
    except UnsupportedDeterministicPlan:
        pass
    else:
        raise AssertionError("a HAVING over different values lowered")


def test_a_rows_average_leaves_its_blank_cells_out():
    """"Who averaged more than 9.0" of five judges, one of whom gave no mark to one skater: the average of a row's cells is
    over those that are filled (sql_ast.RowAverage), and a row of none has none, neither 0 nor a place in a ranking. Until
    2026-12-28 the typed query had only their sum. By hand: 9, 9.5 and 9.1 average 9.2; 8.5 and 9.5, the middle one blank,
    9; 9.25 alone itself; one third of 10 is 3.33333333333333333333 at the twenty places both programs divide to. Shown,
    kept by, averaged over the rows, a side of a difference and its size: the two programs agree, and the typed query as
    SQLite runs it gives the same. Negative: one column, one column twice, a text, two tables or an expression are none."""
    import sqlite3
    from contextlib import closing

    from engine.sql_ast import Abs, ASTValidationError, BooleanExpr, RowAverage, render_query, validate_query

    names = ("one", "two", "three")
    cells = {"Ana": (9, 9.5, 9.1), "Bea": (8.5, None, 9.5), "Cay": (None, None, None), "Dot": (None, 9.25, None), "Eva": (10, 0, 0)}
    schema = [{"table": "marks", "name": "line", "affinity": "INTEGER", "values": list(range(len(cells)))}, {"table": "marks", "name": "skater", "affinity": "TEXT", "values": list(cells)},
              *({"table": "marks", "name": name, "affinity": "REAL", "values": [held[at] for held in cells.values()]} for at, name in enumerate(names)), {"table": "marks", "name": "aim", "affinity": "REAL", "values": [9] * 5}]
    said = ", ".join(f"({at}, '{name}', {', '.join('NULL' if cell is None else str(cell) for cell in held)}, 9)" for at, (name, held) in enumerate(cells.items()))
    statements = ["CREATE TABLE conversation.marks (line INTEGER PRIMARY KEY, skater TEXT, one NUMERIC, two NUMERIC, three NUMERIC, aim NUMERIC)", f"INSERT INTO conversation.marks VALUES {said}"]
    skater, line, aim = ColumnRef("marks", "skater", SQLType.TEXT), ColumnRef("marks", "line", SQLType.INTEGER), ColumnRef("marks", "aim", SQLType.REAL)
    marks = tuple(ColumnRef("marks", name, SQLType.REAL) for name in names)
    own, zero = RowAverage(marks), Literal(0)
    held, first = Comparison(own, "IS NOT", Literal(None)), (OrderTerm(line),)
    a_third = "3.33333333333333333333"

    def listed(value, *where, order=first, **more):
        return SelectQuery((SelectItem(skater, "skater"), SelectItem(value, "value")), "marks", where=BooleanExpr("AND", (held, *where)) if where else held, order_by=order, **more)

    for name, query, expected in (
            ("each", listed(own), [("Ana", "9.2"), ("Bea", "9"), ("Dot", "9.25"), ("Eva", a_third)]),
            ("above", listed(own, Comparison(own, ">", Literal(9))), [("Ana", "9.2"), ("Dot", "9.25")]),
            ("apart", listed(BinaryExpr(own, "-", aim), Comparison(BinaryExpr(own, "-", aim), ">=", zero)), [("Ana", "0.2"), ("Bea", "0"), ("Dot", "0.25")]),
            ("size", listed(Abs(BinaryExpr(own, "-", aim)), Comparison(skater, "=", Literal("Eva", SQLType.TEXT))), [("Eva", "5.66666666666666666667")]),
            ("best", listed(own, order=(OrderTerm(own, "DESC"),), limit=1, with_ties=True), [("Dot", "9.25")])):
        validate_query(query)
        result = _execute_fixture(lower_select_query(name, query, schema, ()), statements, estimated_rows=len(cells))
        assert result.mode.value == "verify" and [(row["skater"], str(row["value"])) for row in result.rows] == expected, (name, result.mode, result.rows)
        with closing(sqlite3.connect(":memory:")) as connection:
            for statement in statements:
                connection.execute(statement.replace("conversation.", ""))
            plain = connection.execute(render_query(query)).fetchall()
        assert [key for key, _value in plain] == [key for key, _value in expected] and all(abs(value - float(by_hand)) < 1e-9 for (_key, value), (_same, by_hand) in zip(plain, expected)), (name, plain)
    highest = SelectQuery((SelectItem(Aggregate("AVG", own), "value"),), "marks", where=held)
    result = _execute_fixture(lower_select_query("all", highest, schema, ()), statements, estimated_rows=len(cells))
    assert abs(float(result.rows[0]["value"]) - (9.2 + 9 + 9.25 + 10 / 3) / 4) < 1e-9, result.rows
    text, other = ColumnRef("marks", "skater", SQLType.TEXT), ColumnRef("others", "one", SQLType.REAL)
    for bad in (marks[:1], (marks[0], marks[0]), (marks[0], text), (marks[0], other), (marks[0], BinaryExpr(marks[1], "+", marks[2]))):
        try:
            validate_query(SelectQuery((SelectItem(RowAverage(bad)),), "marks"))
        except ASTValidationError:
            continue
        raise AssertionError(f"no average of a row: {bad}")


def test_a_figure_worked_out_for_each_group_runs_in_both_programs():
    # "What percentage of orders were returned in each region": each region's returned orders over all of its orders,
    # where one grouped statement gives both counts, the first with rows of its own (sql_ast Aggregate.where). Until
    # 2026-12-25 no plan had a figure with rows of its own, nor a calculation of a group's own figures, and the
    # question was answered with each region's count, or with one share of all the orders.
    import sqlite3
    from contextlib import closing

    from engine.deterministic.lower import UnsupportedDeterministicPlan
    from engine.sql_ast import ASTValidationError, BlankAsZero, ScalarSubquery, render_query, validate_query

    region = ColumnRef("orders", "region", SQLType.TEXT)
    status = ColumnRef("orders", "status", SQLType.TEXT)
    amount = ColumnRef("orders", "amount", SQLType.REAL)
    line = ColumnRef("orders", "line", SQLType.INTEGER)
    rows = [("North", "returned", 10), ("South", "kept", 40), ("North", "kept", 30), ("East", "kept", 20), ("South", "returned", 10), ("West", "lost", None), ("East", "kept", 20)]
    schema = [{"table": "orders", "name": "line", "affinity": "INTEGER", "values": list(range(len(rows)))},
              {"table": "orders", "name": "region", "affinity": "TEXT", "values": [row[0] for row in rows]},
              {"table": "orders", "name": "status", "affinity": "TEXT", "values": [row[1] for row in rows]},
              {"table": "orders", "name": "amount", "affinity": "REAL", "values": [row[2] for row in rows]}]
    said = ", ".join(f"({at}, '{row[0]}', '{row[1]}', {'NULL' if row[2] is None else row[2]})" for at, row in enumerate(rows))
    statements = ["CREATE TABLE conversation.orders (line INTEGER PRIMARY KEY, region TEXT, status TEXT, amount NUMERIC)", f"INSERT INTO conversation.orders VALUES {said}"]
    returned = Comparison(status, "=", Literal("returned", SQLType.TEXT))
    count, total = Aggregate("COUNT", Star()), Aggregate("SUM", amount)
    first = OrderTerm(Aggregate("MIN", line))

    def by_region(value, *order, having=False, **more):
        return SelectQuery((SelectItem(region, "region"), SelectItem(value, "value")), "orders", group_by=(region,), order_by=order or (first,),
                           having=Comparison(value, "IS NOT", Literal(None)) if having else None, **more)

    rate = BinaryExpr(replace(count, where=returned), "/", count)
    lost = BinaryExpr(BlankAsZero(replace(total, where=returned)), "-", BlankAsZero(replace(total, where=Comparison(status, "=", Literal("kept", SQLType.TEXT)))))
    share = BinaryExpr(total, "/", ScalarSubquery(SelectQuery((SelectItem(total, "value"),), "orders")))
    average = Aggregate("AVG", amount, where=returned)
    spread = BinaryExpr(Aggregate("MAX", amount), "-", Aggregate("MIN", amount))
    for name, query, expected in (
            ("rate", by_region(rate), [("North", 0.5), ("South", 0.5), ("East", 0), ("West", 0)]),       # none returned is a rate of 0, no group lost
            ("less", by_region(lost), [("North", -20), ("South", -30), ("East", -40), ("West", 0)]),      # a total of no order is 0
            ("share", by_region(share, having=True), [("North", 40 / 130), ("South", 50 / 130), ("East", 40 / 130)]),     # no amount, no share
            ("spread", by_region(spread, having=True), [("North", 20), ("South", 30), ("East", 0)]),
            ("returned", by_region(BinaryExpr(average, "-", Aggregate("AVG", amount)), having=True), [("North", -10), ("South", -15)]),
            ("highest", by_region(rate, OrderTerm(rate, "DESC"), limit=1, with_ties=True), [("North", 0.5), ("South", 0.5)]),      # tied groups both answer
            ("lowest", by_region(spread, OrderTerm(spread, "ASC"), having=True, limit=1, with_ties=True), [("East", 0)]),          # a group with no figure is no lowest
            ("second", by_region(share, OrderTerm(share, "DESC"), OrderTerm(region), having=True, limit=1, offset=1), [("East", 40 / 130)])):
        validate_query(query)
        plan = lower_select_query(name, query, schema, ())
        result = _execute_fixture(plan, statements, estimated_rows=len(rows))
        assert result.mode.value == "verify", (name, result.mode)       # both programs ran and agreed
        held = [(row["region"], float(row["value"])) for row in result.rows]
        assert [key for key, _ in held] == [key for key, _ in expected] and all(abs(a - b) < 1e-9 for (_, a), (_, b) in zip(held, expected)), (name, held)
        # the typed query itself, as SQLite runs it, gives the same rows
        with closing(sqlite3.connect(":memory:")) as connection:
            for statement in statements:
                connection.execute(statement.replace("conversation.", ""))
            plain = [(key, float(value)) for key, value in connection.execute(render_query(query))]
        assert [key for key, _ in plain] == [key for key, _ in expected] and all(abs(a - b) < 1e-9 for (_, a), (_, b) in zip(plain, expected)), (name, plain)
    # each figure is reduced once, however often the calculation reads it: the change as a share of where it started
    change = BinaryExpr(BinaryExpr(total, "-", replace(total, where=returned)), "/", replace(total, where=returned))
    plan = lower_select_query("change", by_region(change, having=True), schema, ())
    assert [len(view.aggregates) for view in plan.views if isinstance(view, ReducedView)] == [3], plan.views       # the two totals and the first line
    # a figure's own rows are kept by their cells: no aggregate and no query of its own stands in them
    whole = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", amount), "value"),), "orders"))
    for bad in (Comparison(count, ">", Literal(1)), Comparison(amount, ">", whole)):
        try:
            validate_query(by_region(replace(count, where=bad)))
        except ASTValidationError:
            pass
        else:
            raise AssertionError("a figure's own rows were kept by another figure")
    # groups are kept by a figure worked out of their own, and by no other
    try:
        lower_select_query("kept", replace(by_region(total), having=Comparison(total, ">", Literal(10))), schema, ())
    except UnsupportedDeterministicPlan:
        pass
    else:
        raise AssertionError("a HAVING over a plain total lowered")


def test_lowering_does_not_treat_a_repeated_foreign_id_as_row_identity():
    query = SelectQuery(
        select=(
            SelectItem(
                Aggregate(
                    "SUM",
                    ColumnRef("orders", "amount", SQLType.REAL),
                ),
                "total_amount",
            ),
        ),
        from_table="orders",
    )
    schema = [
        {
            "table": "orders",
            "name": "customer_id",
            "affinity": "INTEGER",
            "values": [1, 1],
        },
        {
            "table": "orders",
            "name": "amount",
            "affinity": "REAL",
            "values": [10, 20],
        },
    ]
    plan = lower_select_query("total_amount", query, schema, ())
    keys = {
        column.name for column in plan.table("orders").columns if column.primary_key
    }
    assert keys == {"customer_id", "amount"}
    engine = _sqlite_engine()
    with engine.connect() as connection:
        connection.execute(text("ATTACH DATABASE ':memory:' AS conversation"))
        connection.execute(
            text(
                "CREATE TABLE conversation.orders "
                "(customer_id INTEGER NOT NULL, amount NUMERIC NOT NULL)"
            )
        )
        connection.execute(
            text("INSERT INTO conversation.orders VALUES (1, 10), (1, 20)")
        )
        result = DeterministicAnalysis(plan, conversation_schema="conversation").run(
            connection, mode="verify", estimated_rows=2
        )
    assert result.rows == ({"total_amount": 30},)


def test_plan_rejects_an_ambiguous_combined_relationship():
    original = _plan()
    source = original.table("orders")
    orders = TableSpec(
        source.name,
        source.class_name,
        source.attribute,
        source.schema,
        source.columns,
        source.relationships
        + (
            RelationshipSpec(
                "account_owner",
                "customers",
                ("customer_id",),
                ("customer_id",),
            ),
        ),
    )
    try:
        AnalysisPlan(
            original.slug,
            (orders,) + original.tables[1:],
            original.views,
        )
        raise AssertionError("an ambiguous combined join was accepted")
    except ValueError as exc:
        assert "exactly one relationship" in str(exc)


def assert_one_query(result, connection):
    """The run's program as one query (GeneratedSQL.query), asked alone with none of its stages made before it, gives
    its output's rows, and defines every stage it names."""
    from engine.deterministic.runtime import _number, execute_sql

    program = result.emission.sql
    output, query = program.manifest["output"], program.query
    numeric = set(program.manifest["view_numbers"].get(output, ()))
    rows = tuple({column: _number(value) if column in numeric else value for column, value in row._mapping.items()}
                 for row in connection.exec_driver_sql(query))
    assert rows == execute_sql(program, connection), query
    named = [name for name in program.manifest["views"] if name != output and f'"{name}"' in query]
    assert all(f'"{name}" AS (\n' in query for name in named), query


def _execute_fixture(plan, statements, mode="verify", estimated_rows=3):
    engine = _sqlite_engine()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS conversation")
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS knowledgebase")
            for statement in statements:
                connection.exec_driver_sql(statement)
            result = DeterministicAnalysis(plan, conversation_schema="conversation").run(
                connection,
                mode=mode,
                estimated_rows=estimated_rows,
            )
            assert_one_query(result, connection)
            return result
    finally:
        engine.dispose()


def test_an_entry_that_stacks_sheets_alike_is_a_stage_of_both_programs():
    """The lines of several sheets of one layout stand in one table, and the plan's entry over it says so
    (CombinedView.stacked): it is a stage of its own in the SQL and in the Python, which agree on its lines, where an
    entry over one plain table is read inside the next stage (rule 4 of docs/SHEETS_AS_REASONING.md: a sheet repeating
    the upload). Two branches that read it share it, as they share a join. "The total of Amount on Aston and Bexley
    together" showed a total said to be made from Aston alone (2026-12-25)."""
    from engine.deterministic.lower import shared_entries

    items = TableSpec("items", "Item", "items", "conversation",
                      (ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False), ColumnSpec("tab", "tab", SQLType.TEXT), ColumnSpec("amount", "amount", SQLType.INTEGER)))
    statements = ["CREATE TABLE conversation.items (id INTEGER, tab TEXT, amount INTEGER)",
                  "INSERT INTO conversation.items VALUES (1,'Aston',10), (2,'Aston',40), (3,'Aston',30), (4,'Bexley',25), (5,'Bexley',5), (6,'Bexley',15)"]
    total = lambda source, name="amount_total": ReducedView(name, source, (AggregateValue("total", "SUM", ColumnValue("items", "amount")),))     # noqa: E731
    for stacked, views in ((True, ["amount_combined", "amount_total"]), (False, ["amount_total"])):
        result = _execute_fixture(AnalysisPlan("amount", (items,), (CombinedView("amount_combined", ("items",), stacked=stacked), total("amount_combined"))), statements, estimated_rows=6)
        assert result.rows == ({"total": 125},) and result.emission.sql.manifest["views"] == views, (stacked, result.emission.sql.manifest["views"])
        assert [len(rows) for rows in result.view_rows] == ([6, 1] if stacked else [1]), result.view_rows
    kept = lambda name, source, tab: FilteredView(name, source, PredicateValue(ColumnValue("items", "tab"), "=", LiteralValue(tab)))     # noqa: E731
    branches = lambda stacked: [CombinedView("aston_combined", ("items",), stacked=stacked), kept("aston_filtered", "aston_combined", "Aston"), total("aston_filtered", "aston_total"),     # noqa: E731
                                CombinedView("bexley_combined", ("items",), stacked=stacked), kept("bexley_filtered", "bexley_combined", "Bexley"), total("bexley_filtered", "bexley_total")]
    shared = shared_entries(branches(True))
    assert [view.name for view in shared] == ["aston_combined", "aston_filtered", "aston_total", "bexley_filtered", "bexley_total"] and shared[3].source == "aston_combined", shared
    assert [view.name for view in shared_entries(branches(False))] == [view.name for view in branches(False)], "an entry over one plain table is no sheet to share"


def test_full_results_are_independent_of_trace_preview_limit():
    table = TableSpec(
        "items",
        "Item",
        "items",
        "conversation",
        (ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),),
    )
    plan = AnalysisPlan(
        "ids",
        (table,),
        (
            CombinedView("ids_combined", ("items",)),
            ProjectedView(
                "ids_result",
                "ids_combined",
                (SelectedValue("id", ColumnValue("items", "id")),),
            ),
        ),
    )
    statements = [
        "CREATE TABLE conversation.items (id INTEGER PRIMARY KEY)",
        "INSERT INTO conversation.items VALUES "
        + ",".join(f"({i})" for i in range(75)),
    ]
    for mode in ("sql", "python", "verify"):
        result = _execute_fixture(plan, statements, mode, 75)
        assert len(result.rows) == 75, mode
        assert len(result.record()["views"][-1]["rows"]) == 50


def test_composite_relationship_executes_and_preserves_both_join_keys():
    parent = TableSpec(
        "parents",
        "Parent",
        "parents",
        "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),
            ColumnSpec(
                "region", "region", SQLType.INTEGER, primary_key=True, nullable=False
            ),
            ColumnSpec("label", "label", SQLType.TEXT),
        ),
    )
    child = TableSpec(
        "children",
        "Child",
        "children",
        "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),
            ColumnSpec("parent_id", "parent_id", SQLType.INTEGER),
            ColumnSpec("region", "region", SQLType.INTEGER),
        ),
        (
            RelationshipSpec(
                "parent", "parents", ("parent_id", "region"), ("id", "region")
            ),
        ),
    )
    plan = AnalysisPlan(
        "labels",
        (child, parent),
        (
            CombinedView("labels_combined", ("children", "parents")),
            ProjectedView(
                "labels_result",
                "labels_combined",
                (SelectedValue("label", ColumnValue("parents", "label")),),
            ),
        ),
    )
    result = _execute_fixture(
        plan,
        [
            "CREATE TABLE conversation.parents (id INTEGER, region INTEGER, label TEXT)",
            "CREATE TABLE conversation.children (id INTEGER, parent_id INTEGER, region INTEGER)",
            "INSERT INTO conversation.parents VALUES (1,1,'west'), (1,2,'east')",
            "INSERT INTO conversation.children VALUES (10,1,2)",
        ],
    )
    assert result.rows == ({"label": "east"},)


def test_multihop_missing_references_and_prior_calculations_match_sql():
    original = _plan()
    orders = replace(
        original.table("orders"),
        relationships=(original.table("orders").relationship("city"),),
    )
    plan = AnalysisPlan(
        "amount",
        (orders, original.table("city"), original.table("country")),
        (
            CombinedView("amount_combined", ("orders",)),
            CalculatedView(
                "amount_calculated",
                "amount_combined",
                (SelectedValue("gross", ColumnValue("orders", "amount")),),
            ),
            EnrichedView(
                "amount_enriched",
                "amount_calculated",
                (Enrichment("country", "orders", ("city", "country")),),
            ),
            ReducedView(
                "amount_total",
                "amount_enriched",
                (AggregateValue("total", "SUM", ViewValue("gross")),),
            ),
        ),
    )
    result = _execute_fixture(
        plan,
        [
            "CREATE TABLE conversation.orders (order_id INTEGER, customer_id INTEGER, amount NUMERIC, city TEXT)",
            "CREATE TABLE knowledgebase.city (qid TEXT, name TEXT, country TEXT)",
            "CREATE TABLE knowledgebase.country (qid TEXT, name TEXT)",
            "INSERT INTO conversation.orders VALUES (1,1,10,'Paris'), (2,1,20,'missing'), (3,1,40,'orphan')",
            "INSERT INTO knowledgebase.city VALUES ('Paris','Paris','FR'), ('orphan','Unknown','missing')",
            "INSERT INTO knowledgebase.country VALUES ('FR','France')",
        ],
    )
    assert result.rows == ({"total": 10},)
    # The one-sheet entry is read inside the calculated stage; it is not a stage of its own.
    assert result.emission.sql.manifest["views"] == [
        "amount_calculated", "amount_enriched", "amount_total",
    ]
    assert [len(rows) for rows in result.view_rows] == [3, 1, 1]


def test_direct_execution_context_and_explicit_mode_fail_closed():
    from engine.deterministic.context import (
        current_analysis_context,
        enforce_execution_response,
    )
    from mcp_server.engine_client import shape_reason_response

    with analysis_execution_context(None, "c_" + "4" * 32, execution_mode="python"):
        assert current_analysis_context().slug == "query"
        assert current_analysis_context().execution_mode == "python"
        set_execution_record({"mode": "python"})
        with analysis_execution_context(None, "c_" + "5" * 32):
            assert current_analysis_context().slug == "query"
            assert current_analysis_context().execution_mode is None
            assert current_execution_record() is None
        assert current_execution_record() == {"mode": "python"}
    answer = {"result": {"columns": ["n"], "rows": [[1]]}}
    for mode in ("python", "verify"):
        rejected = enforce_execution_response(answer, mode)
        assert rejected.get("error") and "result" not in rejected
        assert rejected["execution"]["verified"] is False
        assert shape_reason_response(rejected, None)["status"] == "error"
    for mode in (None, "sql", "auto"):
        allowed = enforce_execution_response(answer, mode)
        assert allowed["execution"]["actual"] == "sql"
        assert allowed["execution"]["implementation"] == "sql_executor"
        assert allowed["execution"]["fallback_reason"] is None
    recovered = enforce_execution_response(
        {
            **answer,
            "deterministic": {
                "mode": "sql",
                "fallback_reason": "PythonRowLimitExceeded: bounded",
            },
        },
        "auto",
    )
    assert recovered["execution"]["fallback_reason"].endswith("bounded")
    verified = enforce_execution_response(
        {**answer, "deterministic": {"mode": "verify"}}, "verify"
    )
    shaped = shape_reason_response(verified, None)
    assert shaped["execution"]["verified"] is True
    assert shaped["deterministic"]["mode"] == "verify"
    assert current_analysis_context() is None and current_execution_record() is None


def test_parity_never_rounds_away_large_decimal_differences():
    from engine.deterministic.runtime import VerificationMismatch, assert_equivalent

    left = Decimal(1234567890123456789012345678901234567890)
    right = Decimal(1234567890123456789012345678901234567891)
    try:
        assert_equivalent(({"n": left},), ({"n": right},))
    except VerificationMismatch:
        pass
    else:
        raise AssertionError("parity hid a precision mismatch")
    assert_equivalent(
        ({"n": Decimal("1.00")}, {"n": Decimal("1.1")}),
        ({"n": Decimal("1.10")}, {"n": 1}),
    )


def test_lowering_requires_identity_evidence_after_numeric_coercion():
    """A column is the ORM identity only when its values, coerced as the upload stores them, are proven unique:
    unknown values, '01' and 1, or an empty value leave the identity to the table's SQLite row id."""
    query = SelectQuery(
        (SelectItem(ColumnRef("items", "id", SQLType.INTEGER)),), "items"
    )
    for values in (None, ["01", 1], [None, 1]):
        schema = [{"table": "items", "name": "id", "affinity": "INTEGER"}]
        if values is not None:
            schema[0]["values"] = values
        table = lower_select_query("ids", query, schema, ()).table("items")
        keys = [column.name for column in table.columns if column.primary_key]
        assert keys == ["rowid"], f"unproven identity accepted: {values} -> {keys}"
    schema = [{"table": "items", "name": "id", "affinity": "INTEGER", "values": [1, 2]}]
    table = lower_select_query("ids", query, schema, ()).table("items")
    assert [column.name for column in table.columns if column.primary_key] == ["id"]


def test_grouped_projection_keeps_select_order_when_group_by_order_differs():
    a, b = (
        ColumnRef("items", "a", SQLType.INTEGER),
        ColumnRef("items", "b", SQLType.INTEGER),
    )
    query = SelectQuery(
        (
            SelectItem(b, "b"),
            SelectItem(a, "a"),
            SelectItem(Aggregate("COUNT", Star()), "n"),
        ),
        "items",
        group_by=(a, b),
    )
    schema = [
        {"table": "items", "name": name, "affinity": "INTEGER", "values": values}
        for name, values in (("a", [1, 2]), ("b", [10, 20]))
    ]
    plan = lower_select_query("groups", query, schema, ())
    assert plan.view_columns()["groups_total"] == ("b", "a", "n")
    result = _execute_fixture(
        plan,
        [
            "CREATE TABLE conversation.items (a INTEGER, b INTEGER)",
            "INSERT INTO conversation.items VALUES (1,10),(2,20)",
        ],
    )
    assert list(result.rows[0]) == ["b", "a", "n"]


def test_integer_division_uses_decimal_and_sql_null_semantics():
    from engine.deterministic.operators import DIVIDE, AverageState

    assert DIVIDE(1, 2) == Decimal("0.5")
    assert DIVIDE(1, 3) == Decimal("0.33333333333333333333")
    assert DIVIDE(1, 0) is None and DIVIDE(None, 1) is None
    assert AverageState().value is None
    assert AverageState(Decimal(1), 3).value == DIVIDE(1, 3)


def test_mutating_constructor_lists_cannot_change_an_emitted_plan():
    original = _plan()
    tables, views = list(original.tables), list(original.views)
    plan = AnalysisPlan(original.slug, tables, views)
    source = PythonEmitter().emit(plan).source_sha256
    tables.clear()
    views.clear()
    assert PythonEmitter().emit(plan).source_sha256 == source


def test_collection_enrichment_is_rejected_before_generation():
    original = _plan()
    orders = original.table("orders")
    orders = replace(
        orders,
        relationships=tuple(
            replace(edge, many=True) if edge.attribute == "city" else edge
            for edge in orders.relationships
        ),
    )
    try:
        AnalysisPlan(original.slug, (orders,) + original.tables[1:], original.views)
    except ValueError as exc:
        assert "scalar relationships" in str(exc)
    else:
        raise AssertionError("unsupported collection traversal was accepted")


def test_collection_combined_relationship_is_rejected_before_generation():
    original = _plan()
    orders = original.table("orders")
    orders = replace(
        orders,
        relationships=tuple(
            replace(edge, many=True) if edge.attribute == "customer_id" else edge
            for edge in orders.relationships
        ),
    )
    try:
        AnalysisPlan(original.slug, (orders,) + original.tables[1:], original.views)
    except ValueError as exc:
        assert "combined views currently require scalar relationships" in str(exc)
    else:
        raise AssertionError("unsupported collection join was accepted")


def test_colliding_generated_class_cannot_replace_the_result_type():
    original = _plan()
    orders = replace(original.table("orders"), class_name="AnalysisResult")
    plan = AnalysisPlan(original.slug, (orders,) + original.tables[1:], original.views)
    try:
        PythonEmitter().emit(plan)
    except ValueError as exc:
        assert "names collide" in str(exc)
    else:
        raise AssertionError("a generated class silently replaced AnalysisResult")


def test_resolved_secondary_relationship_returns_real_knowledgebase_objects():
    from engine.deterministic.plan import JunctionValue
    from engine.deterministic.runtime import (
        assert_equivalent,
        execute_python,
        execute_sql_views,
        materialized_python_views,
    )

    plan = _plan()
    bridge = TableSpec(
        "resolved cities",
        "ResolvedCity",
        "resolved_city",
        "conversation",
        (
            ColumnSpec("cell", "cell", SQLType.TEXT, True, False),
            ColumnSpec("qid", "qid", SQLType.TEXT),
            ColumnSpec("column", "column", SQLType.TEXT),
        ),
    )
    eq = lambda a, b: PredicateValue(a, "=", b)
    relationship = RelationshipSpec(
        "city",
        "city",
        ("city",),
        ("qid",),
        condition=JunctionValue(
            "AND",
            (
                eq(ColumnValue("orders", "city"), ColumnValue(bridge.name, "cell")),
                eq(ColumnValue(bridge.name, "column"), LiteralValue("city")),
            ),
        ),
        secondary=bridge.name,
        secondary_condition=eq(
            ColumnValue(bridge.name, "qid"), ColumnValue("city", "qid")
        ),
    )
    orders = replace(
        plan.table("orders"),
        relationships=(plan.table("orders").relationships[0], relationship),
    )
    plan = replace(plan, tables=(orders, *plan.tables[1:], bridge))
    engine = _sqlite_engine()
    with engine.begin() as connection:
        for schema in ("conversation", "knowledgebase"):
            connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {schema}")
        for sql in (
            "CREATE TABLE conversation.orders(order_id INTEGER, customer_id INTEGER, amount NUMERIC, city TEXT)",
            "CREATE TABLE conversation.customers(customer_id INTEGER, name TEXT)",
            'CREATE TABLE conversation."resolved cities"(cell TEXT, qid TEXT, "column" TEXT)',
            "CREATE TABLE knowledgebase.city(qid TEXT, name TEXT, country TEXT)",
            "CREATE TABLE knowledgebase.country(qid TEXT, name TEXT)",
            "INSERT INTO conversation.orders VALUES (1, 1, 10, 'Paris'), (2, 1, 20, 'missing')",
            "INSERT INTO conversation.customers VALUES (1, 'Alice')",
            """INSERT INTO conversation."resolved cities" VALUES ('Paris', 'Q90', 'city')""",
            "INSERT INTO knowledgebase.city VALUES ('Q90', 'Paris', 'Q142')",
            "INSERT INTO knowledgebase.country VALUES ('Q142', 'France')",
        ):
            connection.exec_driver_sql(sql)
        package = PythonEmitter().emit(plan)
        result = execute_python(
            package, connection, schema_map={"conversation": "conversation"}
        )
        assert result.views[0].rows[0].orders.city.name == "Paris"
        assert result.views[0].rows[0].orders.city.country.name == "France"
        for python_rows, sql_rows in zip(
            materialized_python_views(result, plan),
            execute_sql_views(SQLEmitter().emit(plan), connection),
            strict=True,
        ):
            assert_equivalent(python_rows, sql_rows)
        assert "secondary=lambda: Base.metadata.tables" in package.files["orders.py"]


def test_correlated_operators_sort_and_outer_join_are_readable_and_equivalent():
    from engine.deterministic.plan import SortedView, SortValue, WindowView
    from engine.deterministic.runtime import (
        assert_equivalent,
        execute_python,
        execute_sql_views,
        materialized_python_views,
    )

    observation = TableSpec(
        "observation",
        "Observation",
        "observation",
        "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, True, False),
            ColumnSpec("year", "year", SQLType.INTEGER),
            ColumnSpec("amount", "amount", SQLType.INTEGER),
        ),
    )
    engine = _sqlite_engine()
    with engine.begin() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS conversation")
        connection.exec_driver_sql(
            "CREATE TABLE conversation.observation(id INTEGER, year INTEGER, amount INTEGER)"
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation.observation VALUES (1,2022,10), (2,2023,20), (3,2025,10)"
        )
        for operation, expected in (
            ("share", [Decimal("0.5"), Decimal("0.25"), Decimal("0.25")]),
            ("running", [40, 30, 10]),
            ("yoy", [1]),
        ):
            base = ProjectedView(
                "metric_base",
                "metric_combined",
                (
                    SelectedValue("year", ColumnValue("observation", "year")),
                    SelectedValue("amount", ColumnValue("observation", "amount")),
                ),
            )
            plan = AnalysisPlan(
                "metric",
                (observation,),
                (
                    CombinedView("metric_combined", ("observation",)),
                    base,
                    WindowView(
                        "metric_window",
                        base.name,
                        operation,
                        "metric",
                        ViewValue("amount"),
                        time=ViewValue("year") if operation != "share" else None,
                    ),
                    SortedView(
                        "metric_sorted",
                        "metric_window",
                        (
                            SortValue(ViewValue("metric"), True),
                            SortValue(ViewValue("year")),
                        ),
                    ),
                    ProjectedView(
                        "metric_result",
                        "metric_sorted",
                        (SelectedValue("metric", ViewValue("metric")),),
                    ),
                ),
            )
            package = PythonEmitter().emit(plan)
            result = execute_python(
                package, connection, schema_map={"conversation": "conversation"}
            )
            python_views = materialized_python_views(result, plan)
            sql_views = execute_sql_views(SQLEmitter().emit(plan), connection)
            for python_rows, sql_rows in zip(python_views, sql_views, strict=True):
                assert_equivalent(python_rows, sql_rows)
            assert [row["metric"] for row in python_views[-1]] == expected
            assert [row["metric"] for row in sql_views[-1]] == expected
            assert (
                "metric_window = metric_base.for_each("
                in package.files[package.entrypoint]
            )


def test_sum_or_avg_over_a_text_column_is_refused():
    # 'What is the total population?' summed knowledgebase."city".population, which is stored as text: the Python
    # program concatenated the strings into 1426479827518622326844519127886040 and served it, and the SQL
    # program cannot sum text at all (2026-09-28). Such a plan has no one meaning, so it is refused before
    # either program exists. MIN and MAX of text are an ordering, not arithmetic, and stay.
    table = TableSpec(
        "cities",
        "City",
        "cities",
        "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, primary_key=True, nullable=False),
            ColumnSpec("name", "name", SQLType.TEXT),
            ColumnSpec("population", "population", SQLType.TEXT),
            ColumnSpec("sales", "sales", SQLType.INTEGER),
        ),
    )

    def plan(function, column, carried=False):
        views = [CombinedView("cities_combined", ("cities",))]
        operand = ColumnValue("cities", column)
        if carried:                                   # the column crosses a projection first
            views.append(
                ProjectedView("cities_base", "cities_combined", (SelectedValue(column, operand),))
            )
            operand = ViewValue(column)
        views.append(
            ReducedView("cities_total", views[-1].name, (AggregateValue("total", function, operand),))
        )
        return AnalysisPlan("cities", (table,), tuple(views))

    for function in ("SUM", "AVG"):
        for carried in (False, True):
            try:
                plan(function, "population", carried)
            except ValueError as exc:
                assert "stored as text" in str(exc), exc
            else:
                raise AssertionError(f"{function} over a text column was accepted (carried={carried})")
    plan("SUM", "sales")
    plan("AVG", "sales", carried=True)
    plan("MAX", "population")
    plan("MIN", "name", carried=True)


def test_decomposed_dag_crosses_branches_and_excludes_existing_pairs():
    from engine.deterministic.plan import SortedView, SortValue

    customers = TableSpec(
        "customers", "Customer", "customers", "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, True, False),
            ColumnSpec("customer", "customer", SQLType.TEXT, False, False),
        ),
    )
    products = TableSpec(
        "products", "Product", "products", "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, True, False),
            ColumnSpec("product", "product", SQLType.TEXT, False, False),
        ),
    )
    history = TableSpec(
        "history", "History", "history", "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, True, False),
            ColumnSpec("customer", "customer", SQLType.TEXT, False, True),
            ColumnSpec("product", "product", SQLType.TEXT, False, True),
        ),
    )
    views = (
        CombinedView("offers_customers_combined", ("customers",)),
        ProjectedView(
            "offers_customers_result", "offers_customers_combined",
            (SelectedValue("customer", ColumnValue("customers", "customer")),),
        ),
        SortedView(
            "offers_customers_top", "offers_customers_result",
            (SortValue(ViewValue("customer")),), 2,
        ),
        CombinedView("offers_products_combined", ("products",)),
        ProjectedView(
            "offers_products_result", "offers_products_combined",
            (SelectedValue("product", ColumnValue("products", "product")),),
        ),
        SortedView(
            "offers_products_top", "offers_products_result",
            (SortValue(ViewValue("product")),), 2,
        ),
        CombinedView("offers_history_combined", ("history",)),
        ProjectedView(
            "offers_history_result", "offers_history_combined",
            (
                SelectedValue("customer", ColumnValue("history", "customer")),
                SelectedValue("product", ColumnValue("history", "product")),
            ),
        ),
        CrossView(
            "offers_candidates", "offers_customers_top", "offers_products_top"
        ),
        AntiJoinView(
            "offers_result", "offers_candidates", "offers_history_result",
            (MergeKey("customer", "customer"), MergeKey("product", "product")),
            (SortValue(ViewValue("customer")), SortValue(ViewValue("product"))),
        ),
    )
    plan = AnalysisPlan(
        "offers", (customers, products, history), views, "offers_result",
        (
            PlanSection("customers", "Customers", "top customers", tuple(v.name for v in views[:3])),
            PlanSection("products", "Products", "top products", tuple(v.name for v in views[3:6])),
            PlanSection("history", "History", "purchased pairs", tuple(v.name for v in views[6:8])),
            PlanSection("candidates", "Candidates", "candidate pairs", (views[8].name,), ("customers", "products")),
            PlanSection("result", "Not purchased", "not purchased", (views[9].name,), ("candidates", "history")),
        ),
    )
    result = _execute_fixture(
        plan,
        (
            "CREATE TABLE conversation.customers(id INTEGER PRIMARY KEY, customer TEXT NOT NULL)",
            "CREATE TABLE conversation.products(id INTEGER PRIMARY KEY, product TEXT NOT NULL)",
            "CREATE TABLE conversation.history(id INTEGER PRIMARY KEY, customer TEXT, product TEXT)",
            "INSERT INTO conversation.customers VALUES (1, 'A'), (2, 'B')",
            "INSERT INTO conversation.products VALUES (1, 'X'), (2, 'Y')",
            "INSERT INTO conversation.history VALUES (1, 'A', 'X'), (2, NULL, 'Y')",
        ),
        estimated_rows=6,
    )
    assert result.rows == (
        {"customer": "A", "product": "Y"},
        {"customer": "B", "product": "X"},
        {"customer": "B", "product": "Y"},
    )
    record = result.record()
    assert record["manifest"]["output"] == "offers_result"
    assert record["views"][-1]["inputs"] == [
        "offers_candidates", "offers_history_result"
    ]
    assert ".cross(" in record["views"][-2]["python"]
    assert ".anti_join(" in record["views"][-1]["python"]
    assert "NOT EXISTS" in record["views"][-1]["sql"]


def test_merge_inputs_must_be_flat_value_relations():
    from engine.deterministic.plan import SortedView, SortValue

    items = TableSpec(
        "items", "Item", "items", "conversation",
        (
            ColumnSpec("id", "id", SQLType.INTEGER, True, False),
            ColumnSpec("score", "score", SQLType.INTEGER, False, False),
        ),
    )
    try:
        AnalysisPlan(
            "unsafe",
            (items,),
            (
                CombinedView("unsafe_left", ("items",)),
                SortedView(
                    "unsafe_left_top", "unsafe_left",
                    (SortValue(ColumnValue("items", "score"), True),), 2,
                ),
                CombinedView("unsafe_right", ("items",)),
                SortedView(
                    "unsafe_right_top", "unsafe_right",
                    (SortValue(ColumnValue("items", "score"), True),), 2,
                ),
                CrossView("unsafe_pairs", "unsafe_left_top", "unsafe_right_top"),
            ),
        )
        raise AssertionError("an ORM-object relation reached a flattening merge")
    except ValueError as exc:
        assert "projected or reduced" in str(exc)


def test_section_tree_must_match_the_executable_view_dependencies():
    plan = _plan()
    sections = tuple(
        PlanSection(
            f"stage_{index}", f"Stage {index}", f"stage {index}",
            (view.name,), (() if index == 0 else (f"stage_{index - 1}",)),
        )
        for index, view in enumerate(plan.views)
    )
    AnalysisPlan(plan.slug, plan.tables, plan.views, plan.output, sections)
    wrong = sections[:-1] + (replace(sections[-1], inputs=("stage_0",)),)
    try:
        AnalysisPlan(plan.slug, plan.tables, plan.views, plan.output, wrong)
        raise AssertionError("the displayed section tree diverged from executable inputs")
    except ValueError as exc:
        assert "cross-section view dependencies" in str(exc)


# Discover the contract cases so new tests cannot be omitted from the module runner.
def test_a_slug_naming_wrapper_state_or_python_keyword_still_executes():
    """Durable slugs may collide with wrapper state or Python reserved words.

    Both must execute without changing the workbook/SQL slug.
    """
    items = TableSpec(
        name="items",
        class_name="Item",
        attribute="items",
        schema="conversation",
        columns=(
            ColumnSpec(
                "item_id", "item_id", SQLType.INTEGER, primary_key=True, nullable=False
            ),
            ColumnSpec("amount", "amount", SQLType.INTEGER, nullable=False),
        ),
    )
    for slug in ("session", "row_limit", "yield", "class"):
        plan = AnalysisPlan(
            slug=slug,
            tables=(items,),
            views=(
                CombinedView(f"{slug}_combined", ("items",)),
                ReducedView(
                    f"{slug}_total",
                    f"{slug}_combined",
                    (AggregateValue("total", "SUM", ColumnValue("items", "amount")),),
                ),
            ),
        )
        result = _execute_fixture(
            plan,
            [
                (
                    "CREATE TABLE conversation.items ("
                    "item_id INTEGER PRIMARY KEY, amount INTEGER NOT NULL)"
                ),
                "INSERT INTO conversation.items VALUES (1, 10), (2, 32)",
            ],
            mode="verify",
            estimated_rows=2,
        )
        assert result.rows == ({"total": 42},), (slug, result.rows)
        # the stage record carries the Python beside the SQL for the workbook
        views = result.record()["views"]
        assert all(view["python"] for view in views), slug
        package = PythonEmitter().emit(plan)
        expected_method = f"analysis_{slug}" if slug in {"yield", "class"} else slug
        assert package.manifest["slug"] == slug
        assert package.manifest["entrypoint_method"] == expected_method
        assert f"    def {expected_method}(self) -> AnalysisResult:" in package.files[package.entrypoint]


def test_every_stage_reports_the_exact_python_that_produced_it():
    """A stage's displayed Python must be a literal slice of the module that executed,
    never a re-rendering of the plan, or the workbook would show code that never ran."""
    plan = _plan()
    package = PythonEmitter().emit(plan)
    source = package.files[package.entrypoint]
    sources = package.manifest["view_sources"]
    assert set(sources) == {view.name for view in plan.views}
    for view in plan.views:
        segment = sources[view.name]
        assert segment.startswith(f"        # View: {view.name}\n"), view.name
        assert segment in source, view.name
    assert "view_sources" not in package.record()["manifest"]
    assert package.record()["manifest"]["emitter_version"] == 11
    # A one-sheet entry is no stage: the stage that reads it opens with the upload's ORM load, and that
    # slice of the module is what the sheet shows.
    orders = _plan().table("orders")
    one = AnalysisPlan(
        "amount",
        (replace(orders, relationships=()),),
        (
            CombinedView("amount_combined", ("orders",)),
            ReducedView(
                "amount_total",
                "amount_combined",
                (AggregateValue("total", "SUM", ColumnValue("orders", "amount")),),
            ),
        ),
    )
    package = PythonEmitter().emit(one)
    source = package.files[package.entrypoint]
    sources = package.manifest["view_sources"]
    assert set(sources) == {"amount_total"} and package.manifest["views"] == ["amount_total"]
    assert sources["amount_total"].startswith("        # Rows of orders\n")
    assert "        # View: amount_total\n" in sources["amount_total"]
    assert sources["amount_total"] in source
    assert package.manifest["view_inputs"] == {"amount_total": ["orders"]}


def test_only_a_store_column_is_carried_by_its_name():
    """A converted amount a calculated sheet computes is carried by its store column's name (`_t0__c7_n`, headed
    "Amount → USD"); a decomposition leaf's figure (`spend__value`) is no store column and keeps its formula's header.
    Taking every `a__b` name as a store column headed the complex demos' pair sheets `value` (the served dataset
    suite, 2026-12-15)."""
    from engine.deterministic.plan import ProjectedView, SelectedValue, ViewValue
    from engine.deterministic.service import _carried

    class Names:
        def column(self, table, column):
            return "Amount → USD" if (table, column) == ("_t0", "c7_n") else None

    stages = [ProjectedView("pairs", "leaf", (SelectedValue("value", ViewValue("spend__value")),
                                              SelectedValue("usd", ViewValue("_t0__c7_n"))))]
    assert _carried(stages, Names())["pairs"] == {"usd": ("_t0", "c7_n")}, _carried(stages, Names())
    print("  PASS  only a store column is carried by its name; a leaf's figure keeps its formula")


TESTS = [
    value
    for name, value in sorted(globals().items())
    if name.startswith("test_") and callable(value)
]


def main():
    failed = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(
        f"\ndeterministic emitters: {len(TESTS) - len(failed)} passed, {len(failed)} failed"
    )
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
