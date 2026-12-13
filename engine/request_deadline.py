"""One monotonic budget for queueing, candidate checks and database work."""
from contextvars import ContextVar
import time

_DEADLINE = ContextVar('request_deadline', default=None)


class RequestTimedOut(TimeoutError):
    pass


# A request's budget; one that runs out replies within CLEANUP_SECONDS more (engine/server.py discards its analysis
# under its own CLEANUP_SECONDS deadline). REPLY_SECONDS, the longest an engine reply can take, is how long every
# caller waits for one (mcp_server/engine_client.py, orchestrator/server.py): a shorter wait failed a wide workbook's
# first question the engine was still answering (2026-12-03). A question is never cut short to fit a deadline (owner,
# 2026-12-13): the budget is what Cloud Run's longest request (3,600 s, infra/main.tf and infra/orchestrator.tf) holds
# with the chat's rounds around the engine's reply.
SECONDS = 3500
CLEANUP_SECONDS = 10
REPLY_SECONDS = SECONDS + CLEANUP_SECONDS


def begin(seconds=SECONDS):
    return _DEADLINE.set(time.monotonic() + seconds)


def end(token):
    _DEADLINE.reset(token)


def remaining():
    deadline = _DEADLINE.get()
    if deadline is None:
        return None
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise RequestTimedOut('The analysis timed out. Please retry or narrow the question.')
    return seconds


def expired():
    deadline = _DEADLINE.get()
    return deadline is not None and time.monotonic() >= deadline
