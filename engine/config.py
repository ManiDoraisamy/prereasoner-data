"""Central configuration — the ONE place the engine reads environment variables.

Every knob is an env var so the same image runs locally (docker-compose Postgres, no RTDB) and on Cloud Run
(Cloud SQL + Firebase). Values that must be able to change between test runs (AUTH_TEST_SUB) or that are
security-sensitive (KB_PG_PASSWORD) are read at call time via the helper functions; everything else is
resolved once at import.

Env contract:
  HOST                 bind address for the HTTP server              (default 0.0.0.0)
  PORT                 port for the HTTP server                      (default 8080)
  KB_PG_HOST        Postgres host (or a unix-socket dir path)     (default localhost)
  KB_PG_PORT        Postgres port                                 (default 5432)
  KB_PG_DB          Postgres database name                        (default world)
  KB_PG_USER        Postgres user                                 (default postgres)
  KB_PG_PASSWORD    Postgres password — REQUIRED when connecting  (no default)
  KB_PG_SSLMODE     libpq sslmode for TCP connections             (default prefer)
  RTDB_URL             Firebase RTDB url for live trace streaming — OPTIONAL. Unset => streaming is a
                       clean no-op; the HTTP response still carries the full JSON answer.
  RTDB_TRACE_RETENTION_DAYS age-based trace retention (default 7; enforced by the cleanup job).
  CONVERSATION_RETENTION_DAYS inactivity retention for stored conversations (default 90).
  MAX_CONVERSATIONS_PER_USER durable conversation-count cap (default 1000).
  MAX_CONVERSATION_STORAGE_BYTES per-user stored source/state byte cap (default 1 GiB: the owner, 2026-12-16).
  AUTH_TEST_SUB        TEST-ONLY auth bypass: a fixed principal, skips Firebase token verification.
  APP_ENV              environment name; test bypasses are honored only in development/test.
  DETERMINISTIC_EXECUTION_MODE auto, python, sql, or verify for supported shared plans.
  DETERMINISTIC_PYTHON_ROW_LIMIT maximum estimated input rows selected for Python in auto mode.
  DETERMINISTIC_PERSIST_GENERATED write generated Python outside development when explicitly true.
  DATASET_ATTESTATION_KEY shared engine/orchestrator HMAC key for authenticated dataset claims.
  CORS_ORIGINS         comma-separated exact browser origins; empty disables cross-origin responses.
  PREREASONER_DATA_DIR model/data directory                          (default: engine/data in the package)
  DEVICE               torch device every serving model loads onto: cpu (default) or cuda (serving_device)
  VECTORS              the text vectors every reader of the engine shares (engine/program/stock.py): gemini-embedding-2
                       (default; Gemini Embedding 2 through engine/llm.py ``embed``, no model in the process) or bge-m3
                       (stock bge-m3 on DEVICE, with the typed column head and key head its bundle holds). The bundle
                       names the source its word vectors were built on (kb_words/words.json ``vectors``), and the
                       engine starts on no other

  --- External model: Gemini (engine/llm.py) — the own-data closed questions and choice (the Decisions API),
      reference generation, starter questions, and the chat orchestrator. Always on: no switch ---
  GEMINI_MODEL         Vertex AI Gemini model id (default gemini-3.8-flash)
  DECISIONS_MODEL      Gemini Developer API closed-choice model id (default gemini-decision-2); the mark formula
                       (engine/data/mark.json) is fitted on its probabilities and the engine starts on no other
  QUERY_MODEL          Gemini Developer API model that writes the own-data retry's query (default gemini-4-neon)
  GOOGLE_API_KEY       Gemini Developer API key for the Decisions API and the retry (a deployment secret; never logged)
  GEMINI_LOCATION      Vertex AI location (default global)
  GOOGLE_CLOUD_PROJECT Google Cloud project whose Vertex AI serves Gemini. Credentials are Application Default
                       Credentials (the Cloud Run service account; `gcloud auth application-default login`
                       locally). Unset ⇒ Gemini is unavailable: /api/master/generate answers
                       503 and selection runs without rewriting. Factual presentation is deterministic.
  ENGINE_BASE_URL      where the MCP server reaches this engine over HTTP (default http://127.0.0.1:$PORT)
  ORCH_HOST            bind address for the orchestrator chat server (default 0.0.0.0)
  ORCH_PORT            port for the orchestrator chat server          (default 8090)
  ENGINE_BEARER_TOKEN  read by the STANDALONE MCP server only: the Firebase token to forward to the
                       engine, supplied in its env by whichever MCP client launched it; unset locally
                       (the engine runs with AUTH_TEST_SUB). Never a request field the LLM sees. The
                       orchestrator does NOT use it — it calls engine_client in-process and passes the
                       token explicitly per call, because process env is shared across concurrent turns.
"""
from __future__ import annotations

import os
from pathlib import Path



def _autoload_dotenv():
    """Local-dev convenience: load the repo .env so EVERY process (engine, orchestrator, MCP server,
    tests) reads one config file — run anything with `python -m ...` and it just works. Uses setdefault,
    so real environment variables (Cloud Run, or the orchestrator's per-subprocess overrides) always win.
    Prod has no .env file, so this is a no-op there."""
    p = Path(__file__).resolve().parent.parent / ".env"
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_autoload_dotenv()

# ---------- serving ----------
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8080"))
APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()
CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "").strip()

# ---------- world Postgres ----------
KB_PG_HOST = os.environ.get("KB_PG_HOST", "localhost")
KB_PG_PORT = int(os.environ.get("KB_PG_PORT", "5432"))
KB_PG_DB = os.environ.get("KB_PG_DB", "world")
KB_PG_USER = os.environ.get("KB_PG_USER", "postgres")
KB_PG_SSLMODE = os.environ.get("KB_PG_SSLMODE", "prefer")


def kb_pg_password():
    """The Postgres password, read at connect time. REQUIRED for any world-DB path; a clear error beats a
    psycopg2 auth stack trace."""
    pw = os.environ.get("KB_PG_PASSWORD")
    if not pw:
        raise RuntimeError("KB_PG_PASSWORD is not set — the world Postgres connection needs it")
    return pw


# ---------- Firebase RTDB (trace streaming) — OPTIONAL ----------
RTDB_URL = os.environ.get("RTDB_URL") or None


def rtdb_trace_retention_days() -> int:
    """Bound the operator-selected trace TTL so an accidental value cannot retain data forever."""
    try:
        days = int(os.environ.get("RTDB_TRACE_RETENTION_DAYS", "7"))
    except ValueError:
        days = 7
    return max(1, min(days, 365))


def conversation_retention_days() -> int:
    try:
        days = int(os.environ.get("CONVERSATION_RETENTION_DAYS", "90"))
    except ValueError:
        days = 90
    return max(1, min(days, 3650))


def api_key_hashes() -> dict[str, str]:
    """The API keys this deployment accepts (engine/auth.py), as {sha256 hex of the key: the key's name}, from
    PREREASONER_API_KEYS ("name:sha256hex,name:sha256hex"). The keys themselves are never configured, only their
    hashes; a malformed entry is skipped. Read at call time, so a test sets it before a request."""
    out = {}
    for entry in (os.environ.get("PREREASONER_API_KEYS") or "").split(","):
        name, _, digest = entry.strip().partition(":")
        digest = digest.strip().lower()
        if name.strip() and len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
            out[digest] = name.strip()
    return out


def api_conversation_retention_days() -> int:
    """How long a conversation an API key's chat completions keep lasts after its last turn: each OpenRouter chat
    is one conversation (engine/conversations.py keyed_conversation_id), resent whole on every turn. Thirty days
    (owner, 2026-12-01: a day was too short), under the key's own limits."""
    try:
        days = int(os.environ.get("API_CONVERSATION_RETENTION_DAYS", "30"))
    except ValueError:
        days = 30
    return max(1, min(days, 90))


def max_api_conversations() -> int:
    """Live conversations one API key may hold: one key serves every user of a router."""
    try:
        count = int(os.environ.get("MAX_API_CONVERSATIONS", "100000"))
    except ValueError:
        count = 100_000
    return max(1, min(count, 1_000_000))


def max_api_conversation_storage_bytes() -> int:
    try:
        size = int(os.environ.get("MAX_API_CONVERSATION_STORAGE_BYTES", str(20 * 1024 * 1024 * 1024)))
    except ValueError:
        size = 20 * 1024 * 1024 * 1024
    return max(1024 * 1024, min(size, 200 * 1024 * 1024 * 1024))


def max_conversations_per_user() -> int:
    try:
        count = int(os.environ.get("MAX_CONVERSATIONS_PER_USER", "1000"))
    except ValueError:
        count = 1000
    return max(1, min(count, 1000))


def max_conversation_storage_bytes() -> int:
    """What one person's conversations may hold (engine/conversations.py _check_storage: sources, snapshots, analyses
    and turns). 1 GiB by default (owner, 2026-12-16: "Raise it to 1 GiB"): about 30 large uploads (CDC excess deaths,
    8.7 MB stored) filled the 256 MiB a person held before; the uploads themselves are what fills it."""
    try:
        size = int(os.environ.get("MAX_CONVERSATION_STORAGE_BYTES", str(1024 * 1024 * 1024)))
    except ValueError:
        size = 1024 * 1024 * 1024
    return max(1024 * 1024, min(size, 10 * 1024 * 1024 * 1024))


def auth_test_sub():
    """TEST-ONLY bypass: when AUTH_TEST_SUB is set, auth returns this fixed principal without verifying a
    token. Read at call time so a test can set it before spawning the server.

    HARD PROD GUARD: the bypass is honored only in explicit development/test environments.  Cloud Run
    defaults to production and Terraform sets it explicitly, so a copied local environment cannot
    silently disable authentication in a public deployment."""
    sub = os.environ.get("AUTH_TEST_SUB") or None
    if sub and APP_ENV not in {"development", "test"}:
        print("SECURITY: AUTH_TEST_SUB is set outside development/test — IGNORING it; real token "
              "verification stays enforced.", flush=True)
        return None
    return sub


# ---------- deterministic dual emission ----------
def deterministic_execution_mode() -> str:
    mode = os.environ.get("DETERMINISTIC_EXECUTION_MODE", "auto").strip().lower()
    if mode not in {"auto", "python", "sql", "verify"}:
        raise ValueError(
            "DETERMINISTIC_EXECUTION_MODE must be auto, python, sql, or verify"
        )
    return mode


def deterministic_python_row_limit() -> int:
    try:
        limit = int(os.environ.get("DETERMINISTIC_PYTHON_ROW_LIMIT", "10000"))
    except ValueError as exc:
        raise ValueError("DETERMINISTIC_PYTHON_ROW_LIMIT must be an integer") from exc
    if limit < 0:
        raise ValueError("DETERMINISTIC_PYTHON_ROW_LIMIT must be non-negative")
    return limit


def deterministic_persist_generated() -> bool:
    return os.environ.get("DETERMINISTIC_PERSIST_GENERATED", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


# ---------- model / data ----------
DATA_DIR = Path(os.environ.get("PREREASONER_DATA_DIR") or Path(__file__).resolve().parent / "data")
DEVICE = os.environ.get("DEVICE", "cpu")


def serving_device():
    """The torch device every serving model loads onto (DEVICE: "cpu" or "cuda"). A cuda DEVICE on a machine
    with no usable GPU is a deployment error, raised rather than served on the CPU at a fraction of the speed. On
    cuda the kernels run in deterministic mode (cuBLAS with a fixed workspace), so an answer does not depend on
    which run computed it."""
    import torch

    if DEVICE == "cpu":
        return torch.device("cpu")
    if DEVICE != "cuda":
        raise ValueError(f"DEVICE must be cpu or cuda, not {DEVICE!r}")
    if not torch.cuda.is_available():
        raise RuntimeError("DEVICE=cuda but this machine has no usable CUDA device")
    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")       # read when cuBLAS first starts
    torch.use_deterministic_algorithms(True)
    return torch.device("cuda")


# ---------- External model (Gemini, engine/llm.py) + the MCP layer (docs/MCP.md) ----------
# Static knobs resolve at import. Vertex AI needs no key: it authenticates
# with Application Default Credentials when the first call is made.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_LOCATION = os.environ.get("GEMINI_LOCATION", "global")
DECISIONS_MODEL = os.environ.get("DECISIONS_MODEL", "gemini-decision-2")
VECTORS = os.environ.get("VECTORS", "gemini-embedding-2")
VECTORS_DIMENSIONS = 768        # Gemini Embedding 2's vectors, truncated and unit length (its recommended small size)
QUERY_MODEL = os.environ.get("QUERY_MODEL", "gemini-4-neon")
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT") or None
# The engine's own port (8080 by default) — NOT the orchestrator's PORT. Kept literal so a launcher that
# injects PORT for the orchestrator process (e.g. a dev-server manager) can't accidentally point the MCP
# server at the orchestrator itself. Override ENGINE_BASE_URL explicitly if the engine binds elsewhere.
ENGINE_BASE_URL = os.environ.get("ENGINE_BASE_URL") or "http://127.0.0.1:8080"
ORCH_HOST = os.environ.get("ORCH_HOST", "0.0.0.0")
ORCH_PORT = int(os.environ.get("ORCH_PORT", "8090"))
# How the chat UI should authenticate. "test" => the local AUTH_TEST_SUB bypass (engine is local/stub, no
# Google sign-in). "firebase" => real Google sign-in (engine is the deployed one). Default: inferred from
# whether the engine is on loopback. The orchestrator exposes this to the UI at GET /config.
ORCH_AUTH_MODE = os.environ.get("ORCH_AUTH_MODE") or (
    "test" if ("127.0.0.1" in ENGINE_BASE_URL or "localhost" in ENGINE_BASE_URL) else "firebase")


def llm_model() -> str:
    """Return the Gemini model id every external-model call uses."""
    return GEMINI_MODEL


def llm_configured() -> bool:
    """Return whether Gemini has the configuration it needs. Vertex AI authenticates with ADC (the
    Cloud Run service account in GCP, the user's ADC locally), so a project is all it needs here."""
    return bool(GEMINI_MODEL and GOOGLE_CLOUD_PROJECT)


def decisions_key() -> str | None:
    """The Gemini Developer API key the Decisions API reads (GOOGLE_API_KEY), read when called so a secret mounted
    after import is seen. Never logged."""
    return os.environ.get("GOOGLE_API_KEY") or None
