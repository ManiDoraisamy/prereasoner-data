"""tests/stub_engine.py — a fake Prereasoner engine for testing the layers ABOVE it (MCP server,
orchestrator, chat UI) WITHOUT a seeded world Postgres, model weights, or Docker.

It returns responses in the engine's exact documented shapes (docs/MCP.md): an answer with a `views`
stack (the France=270 demo), a `clarify`, and an `error` — plus /api/dimension and /healthz. This is NOT
the real engine; it is a contract-shaped fixture. The real engine has its own tests (tests/test_*.py) and
is exercised end-to-end only against the deployed Cloud Run service.

Run: python -m tests.stub_engine   (binds 127.0.0.1:$STUB_PORT, default 8080)
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("STUB_PORT", "8080"))

_FRANCE = {
    "question": "total amount in France",
    "sql": ("SELECT SUM(orders.amount) AS total FROM customers "
            "JOIN orders ON orders.customer_id = customers.customer_id "
            "JOIN \"customers_city-city_qid\" b ON lower(b.value)=lower(customers.city) "
            "JOIN knowledgebase.\"city\" ON knowledgebase.\"city\".qid = b.world_key "
            "WHERE knowledgebase.\"city\".country = 'Q142'"),
    "result": {"columns": ["total"], "rows": [[270]]},
    "views": [
        {"name": "base", "op": "world_join",
         "label": "join customers.city → knowledgebase.\"city\"",
         "sql": "JOIN knowledgebase.\"city\" ON qid = b.world_key",
         "columns": ["city", "country"],
         "rows": [["Paris", "Q142"], ["Lyon", "Q142"], ["Berlin", "Q183"]]},
        {"name": "filter", "op": "filter",
         "label": "filter country = France (Q142)",
         "sql": "WHERE knowledgebase.\"city\".country = 'Q142'",
         "columns": ["city", "amount"], "rows": [["Paris", 120], ["Lyon", 150]]},
        {"name": "agg", "op": "group_agg",
         "label": "SUM(amount)",
         "sql": "SELECT SUM(amount) AS total",
         "columns": ["total"], "rows": [[270]]},
    ],
    "meaning_join": "customers.city → knowledgebase.\"city\".country = France (Q142)",
    "model": "engine - composed view stack (STUB)",
    "error": None,
}

_CLARIFY = {
    "question": "",
    "clarify": True,
    "proposed": "total amount by country (there is no 'region' column in your data)",
    "dropped": ["region"],
    "bindings": [],
    "original_sql": "SELECT SUM(amount) FROM orders GROUP BY region  -- 'region' never resolved",
    "model": "engine - clarify (STUB)",
}


def _answer(question: str) -> dict:
    q = (question or "").lower()
    if "region" in q:  # an intentionally ambiguous term -> the clarify gate
        return dict(_CLARIFY, question=question)
    if "france" in q or "french" in q:
        return dict(_FRANCE, question=question)
    # generic answer for anything else
    return {
        "question": question,
        "sql": "SELECT SUM(amount) AS total FROM orders",
        "result": {"columns": ["total"], "rows": [[480]]},
        "views": [{"name": "agg", "op": "group_agg", "label": "SUM(amount)",
                   "sql": "SELECT SUM(amount) AS total FROM orders",
                   "columns": ["total"], "rows": [[480]]}],
        "model": "engine - composed view stack (STUB)",
        "error": None,
    }


# Every Authorization header the stub received, newest last. Lets a test assert WHICH identity the
# engine was actually called with — the thing that matters once the caller is in-process and serving
# concurrent users, where a process-wide token would silently cross requests.
AUTH_SEEN: list[str | None] = []
REQUESTS: list[dict] = []
# jobIds (None for a request without one) whose next /api/reason response is lost: the stub closes
# the connection instead of answering, as a response lost between the services looks to the caller.
LOSE_FIRST_RESPONSE: set[str | None] = set()
# jobIds whose next N /api/reason requests Cloud Run answers "no available instance" (429, not JSON:
# the request never reaches the engine), and jobIds the engine itself refuses with its JSON 429.
NO_INSTANCE: dict[str, int] = {}
ENGINE_RATE_LIMITED: set[str] = set()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj, retry_after=None):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if retry_after:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.rstrip("/") in ("/healthz", "/api/healthz"):
            self._send(200, {"ok": True, "reason": True, "world": True, "dimension": True, "stub": True})
        else:
            self._send(200, {"stub": "POST /api/reason | /api/knowledge | /api/dimension"})

    def do_POST(self):
        AUTH_SEEN.append(self.headers.get("Authorization"))
        n = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self._send(200, {"error": "bad json"}); return
        REQUESTS.append(req)
        path = self.path.rstrip("/")
        if path in ("/api/reason", "/api/knowledge") and NO_INSTANCE.get(req.get("jobId"), 0) > 0:
            NO_INSTANCE[req["jobId"]] -= 1
            body = b"<html><body>Rate exceeded.</body></html>"
            self.send_response(429)
            self.send_header("Content-Type", "text/html; charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/api/reason", "/api/knowledge") and req.get("jobId") in ENGINE_RATE_LIMITED:
            self._send(429, {"error": "request rate limit exceeded"}, retry_after=37)
            return
        if path in ("/api/reason", "/api/knowledge") and req.get("jobId") in LOSE_FIRST_RESPONSE:
            LOSE_FIRST_RESPONSE.discard(req.get("jobId"))
            self.close_connection = True
            return
        if path in ("/api/reason", "/api/knowledge"):
            self._send(200, _answer(req.get("question", "")))
        elif path == "/api/dimension":
            shares = {"INTEGER": 0.0, "NUMERIC": 0.0, "DATE": 0.0, "TIMESTAMP": 0.0, "BOOLEAN": 0.0, "TEXT": 0.0}
            self._send(200, {
                "table": req.get("table") or "data",
                "columns": [
                    {"name": "city", "sql_type": "TEXT", "sql_types": {**shares, "TEXT": 1.0}, "key": None,
                     "knowledgebase_type": "city", "row_type": None},
                    {"name": "amount", "sql_type": "NUMERIC", "sql_types": {**shares, "NUMERIC": 1.0}, "key": None,
                     "knowledgebase_type": None, "row_type": None},
                ],
                "rows": [],
            })
        else:
            self._send(404, {"error": "POST /api/reason | /api/knowledge | /api/dimension"})


def main():
    print(f"STUB engine on http://127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
