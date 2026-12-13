"""Prereasoner engine — the consolidated serving package.

One server (`python -m engine.server`) exposes three endpoints on one process:

  POST /api/reason    — the own-data reader over the request's tables and what they reach in the knowledgebase
                        (Firebase auth + RTDB trace)
  POST /api/knowledge — the same reader under the same contract
  POST /api/dimension — authenticated stateless SQL datatype readout of one table (no Postgres)
  GET  /healthz       — liveness

Configuration is centralized in engine.config (env vars only; see docs/notes/engine.md).
"""
