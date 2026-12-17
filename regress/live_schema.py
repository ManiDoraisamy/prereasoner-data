"""Disposable PostgreSQL schemas for serving-faithful live tests.

Production requests use validated ``c_<32 hex>`` conversation schemas created by
the non-superuser serving role. Live tests must exercise that contract too: fixed
developer schema names can be left behind under an admin owner and turn a healthy
request path into a misleading permission failure.
"""
from __future__ import annotations

import atexit
import os
import uuid
from dataclasses import dataclass


@dataclass
class LiveSchemaLease:
    name: str
    managed: bool
    user_id: str | None = None
    _closed: bool = False

    def close(self) -> None:
        """Drop only a schema allocated by this process; never touch an override."""
        if self._closed or not self.managed:
            return
        self._closed = True
        from engine.pg import _pg
        from engine.tables import qident

        connection = _pg()
        try:
            cursor = connection.cursor()
            if self.user_id:
                cursor.execute(
                    'DELETE FROM "chat"."user_conversation" '
                    'WHERE user_id = %s AND conversation_id = %s',
                    (self.user_id, self.name),
                )
                cursor.execute(
                    'DELETE FROM "chat"."conversation" WHERE conversation_id = %s',
                    (self.name,),
                )
                cursor.execute('DELETE FROM "chat"."user_profile" WHERE user_id = %s',
                               (self.user_id,))
            cursor.execute(f"DROP SCHEMA IF EXISTS {qident(self.name)} CASCADE")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def _register_lease(lease: LiveSchemaLease) -> None:
    """Create the ownership metadata that a production conversation always has."""
    from engine.pg import _pg

    lease.user_id = f"live_test_{uuid.uuid4().hex}"
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute('INSERT INTO "chat"."user_profile" (user_id) VALUES (%s)',
                       (lease.user_id,))
        cursor.execute('INSERT INTO "chat"."conversation" (conversation_id) VALUES (%s)',
                       (lease.name,))
        cursor.execute(
            'INSERT INTO "chat"."user_conversation" (user_id, conversation_id) VALUES (%s, %s)',
            (lease.user_id, lease.name),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def live_schema(env_name: str = "AUTH_TEST_SUB") -> LiveSchemaLease:
    """Return an explicit test schema or allocate a disposable production-shaped one."""
    configured = os.environ.get(env_name)
    lease = LiveSchemaLease(configured or f"c_{uuid.uuid4().hex}", not configured)
    if lease.managed:
        _register_lease(lease)
        atexit.register(lease.close)
    return lease


def served(schema: str, serve, /, *args, mode: str | None = None, **kwargs):
    """One request served as engine/server.py serves it: inside an analysis execution context, on the request's
    own database (engine/prepared.py; the caller's, when it opened one), with the backend actually used reported.
    ``active_sheet`` (a keyword ``serve`` takes) is the tab the client has in view: the request database is opened with
    it here, as engine/server.py's request opens it in KnowledgeReasoner.serve, and the retry it is owed reads it.
    World questions run only this way, through the shared deterministic plan; a live suite that calls ``serve``
    bare exercises no production path."""
    from engine.deterministic.context import analysis_execution_context, enforce_execution_response
    from engine.prepared import request_database

    with analysis_execution_context(None, schema, execution_mode=mode), request_database(kwargs.get("active_sheet")):
        response = enforce_execution_response(serve(*args, **kwargs), mode)
        # The engine answers first: an answer's mark is settled, or the retry it is owed run, by its caller
        # (the chat service, after it has shown the answer). A live suite reads the settled answer.
        owner = getattr(serve, "__self__", None)
        if isinstance(response, dict) and hasattr(owner, "settled") and len(args) >= 2:
            response = owner.settled(response, args[0], args[1], active_sheet=kwargs.get("active_sheet"))
        return response
