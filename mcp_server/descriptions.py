"""Single source of truth for the tool descriptions — imported by both the MCP server (mcp_server/server.py)
and the orchestrator's model-facing tool schemas (orchestrator/orchestrator.py), so the routing-discipline
rules (docs/MCP.md) live in exactly one place and any client inherits them."""

QUERY_DESC = """\
Answer ONE data question over the user's uploaded tables by writing and running real SQL (joined to
registered reference sources when the question needs facts the sheet does not contain), and return the
value plus the exact SQL and the reasoning stack.

WHEN TO CALL THIS (routing discipline — you are the unreliable component, so defer by default):
1. ANY factual number about the user's data must come from this tool — never from your own arithmetic or
   memory. This holds even when the number is buried inside a conversational or strategic question.
2. If the data is already visible in the conversation, you STILL call this tool instead of computing
   in-head. In-head arithmetic is exactly the unreliable thing this tool replaces.
3. Follow-on math on a result (e.g. "the 270 you got, times 1.15") is ONE new call to this tool, not
   in-head work. Express the complete calculation in that call.
4. If the result has status "clarify", surface it to the user verbatim — do NOT fill the gap with a
   plausible answer. The clarification is the product.
5. Call once without decomposition. Only if the engine returns status "decompose", retry the exact
   same question and named-workbook decision once with two to four natural-language subquestions and
   a closed cross/anti_join topology. Never supply SQL, Python, schema-identifier fields, or merge keys;
   each leaf remains an ordinary natural-language question.

INPUT: one complete data question plus a named-workbook decision. Use `create` with a concise snake-case
slug for a distinct analysis; use `modify` with the exact existing analysis_id and slug when the user is
changing or extending that analysis; use `inspect` only to reopen an existing revision. The engine owns
IDs, validates ownership, and performs the necessary joins, reference lookups, filters, grouping, unit
conversion, and typed arithmetic as one inspectable computation. Do not turn branches into independent
tool calls; the bounded retry still creates one engine-owned DAG. Answered, clarify, and error are terminal.
OUTPUT: {status: "answered"|"decompose"|"clarify"|"error", answer:{columns,rows}, sql, clarify,
analysis:{analysis_id,slug,revision,action}}."""

# The chat's own (orchestrator/orchestrator.py): an external MCP client holds the sheets it sends.
SHEETS_DESC = """\
Tell the user what their sheets are: each sheet by name, how many rows it has and what its columns are called.

WHEN TO CALL THIS: the message is about the sheets themselves rather than about what is recorded in them: which
sheets or tables there are, what they contain, what their columns are, how many rows each one has, what this file is,
or what can be asked about it. It takes no input and always covers every sheet.
WHEN NOT TO: any message that asks to see the data itself, all of it or some of its rows, or for a figure, a count, a
name, a date, a list or a comparison from it, or that changes the previous result, however short or loosely worded.
That is `prereasoner_query`, also when the message uses the word sheet, table or column. When a message could be
either, it is `prereasoner_query`."""

DESCRIBE_DESC = """\
Report what Prereasoner reads each column of the user's tables as, in SQL's terms: its SQL type (INTEGER,
NUMERIC, DATE, TIMESTAMP, BOOLEAN, TEXT), whether it is a surrogate key, and the knowledgebase type (city,
country, hospital …) it names, so you know the coverage boundary before routing a question to
`prereasoner_query`. Use it when unsure whether a question's entities are ones Prereasoner can type. It
reports the column typing, not which cells resolved to specific world entities."""
