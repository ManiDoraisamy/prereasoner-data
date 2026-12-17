"""Prereasoner MCP server (stdio) — exposes the auditable engine as MCP tools.

Run: python -m mcp_server.server   (stdio transport; launched by EXTERNAL MCP clients — Claude
Desktop, IDEs, other agents. The chat orchestrator does NOT spawn this: it awaits the same
`engine_client` coroutines in-process, so both entry points share one engine contract.)

The tool DESCRIPTIONS below carry the routing-discipline rules (docs/MCP.md) so ANY MCP client
inherits them. Tools return a JSON string; the client json.loads the text content.
"""
from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from mcp_server import engine_client
from mcp_server.descriptions import DESCRIBE_DESC, QUERY_DESC

mcp = FastMCP("prereasoner")


@mcp.tool(description=QUERY_DESC)
async def prereasoner_query(question: str, tables: list | None = None, job_id: str | None = None,
                            conversation_id: str | None = None,
                            action: str | None = None, slug: str | None = None,
                            analysis_id: str | None = None, revision: int | None = None,
                            decomposition: dict | None = None, source_hash: str | None = None) -> str:
    """See description. `tables` = [{name, data(raw CSV)}] uploads the sheets with the question; a later
    question over the same sheets names them by `conversation_id` and the `source_hash` the answer
    returned, and sends no tables (status 409 means they changed: send the tables again).

    Dataset claims are emitted only by the authenticated chat orchestrator because the engine
    requires a principal-bound transport attestation; arbitrary MCP clients cannot mint them.
    """
    analysis = ({"action": action, "slug": slug, "analysis_id": analysis_id,
                 "revision": revision} if action and slug else None)
    if analysis:
        analysis = {key: value for key, value in analysis.items() if value is not None}
    # A tool call returns one answer: an answer served very likely wrong is retried before it returns.
    try:
        result = await engine_client.settled_query(
            question, tables or [], job_id, conversation_id, analysis=analysis,
            decomposition=decomposition, source_hash=source_hash,
        )
    except engine_client.StoredSourceError as exc:
        if exc.status != 409:
            raise
        # The tool's outcome for a replaced snapshot (docs/MCP.md): the engine's refusal, shaped as every engine error is,
        # with its HTTP status. The chat's turn ends on it instead (engine_client.call_query raises it).
        result = {**engine_client.shape_reason_response({"error": str(exc), "source_hash": exc.source_hash}, job_id),
                  "http_status": 409}
    return json.dumps(result)


@mcp.tool(description=DESCRIBE_DESC)
async def prereasoner_describe(tables: list) -> str:
    """See description. `tables` = [{name, data(raw CSV)}], inline; identity is transport context."""
    return json.dumps(await engine_client.call_describe(tables or []))


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
