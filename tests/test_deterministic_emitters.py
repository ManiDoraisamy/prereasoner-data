"""Hermetic contract tests for the paired deterministic SQL/Python emitters."""

from __future__ import annotations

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


def test_a_share_of_the_whole_runs_in_both_programs():
    # "what share of the total amount comes from Paris?" (2026-10-02): the kept rows' total, crossed with
    # the total of every row and divided, in both programs. The fractions are exact in binary, as SQLite's
    # REAL arithmetic computes them; production divides PostgreSQL NUMERIC.
    from engine.sql_ast import share_of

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
    # A one-output share is stated as a percentage ("0.3" answered "What percentage of orders are from
    # Lyon?", Chrome gate 2026-10-02); the filtered total it divides is not a share, nor is a grouped one.
    from engine.sql_ast import share_output

    assert share_output(paris)
    assert not share_output(filtered) and not share_output(by_city)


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


def _execute_fixture(plan, statements, mode="verify", estimated_rows=3):
    engine = _sqlite_engine()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS conversation")
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS knowledgebase")
            for statement in statements:
                connection.exec_driver_sql(statement)
            return DeterministicAnalysis(plan, conversation_schema="conversation").run(
                connection,
                mode=mode,
                estimated_rows=estimated_rows,
            )
    finally:
        engine.dispose()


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
