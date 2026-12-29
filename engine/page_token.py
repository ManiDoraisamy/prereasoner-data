"""The token that opens one chat of an API key's in the web app's own page (``/embed/<conversation id>``).

A site that keeps a table of its own (a form's responses) sends it with its API key (orchestrator/openai_api.py
``session_id``) and shows the chat over it in a frame: the web app's workbook page, its sheets, steps and answers, for a
person who has no account here. Its server asks for a page token with the API key and gives the browser the token, never
the key.

A token names the key's principal, ONE conversation and the second it ends, signed under the secret the engine and the
chat service share (DATASET_ATTESTATION_KEY, a key of its own derived from it). It opens nothing by itself: a handler
that serves a page says which conversation its request names (engine/auth.py ``verified_identity``), and a token of
another conversation, an expired one, one whose API key the deployment has dropped, or one brought to any other route
verifies as nobody.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time

from engine import config, dataset_attestation

PREFIX = "pg_"                  # beside an API key's "pr_"; a Firebase ID token is a JWT and starts with neither
SECONDS = 12 * 3600             # a working day; the page's host asks for another when its person comes back to it


def is_page_token(token) -> bool:
    return isinstance(token, str) and token.startswith(PREFIX)


def _signature(payload: str) -> str | None:
    secret = dataset_attestation.shared_key()
    if secret is None:
        return None
    own = hmac.new(secret, b"prereasoner page token", hashlib.sha256).digest()
    return hmac.new(own, payload.encode("ascii"), hashlib.sha256).hexdigest()


def mint(principal: str, conversation_id: str, *, now: float | None = None) -> tuple[str, int] | None:
    """(the token that opens ``conversation_id`` as ``principal``, the second it ends), or None where this runtime holds
    no secret to sign with. The caller has checked that the conversation is the principal's."""
    expires = int(now if now is not None else time.time()) + SECONDS
    claims = json.dumps([principal, conversation_id, expires], ensure_ascii=True, separators=(",", ":"))
    payload = base64.urlsafe_b64encode(claims.encode("ascii")).decode("ascii").rstrip("=")
    signature = _signature(payload)
    return (f"{PREFIX}{payload}.{signature}", expires) if signature else None


def _claims(token, now: float | None = None) -> tuple[str, str] | None:
    """(principal, conversation id) of a token this deployment signed, not yet ended, whose API key it still accepts."""
    if not is_page_token(token):
        return None
    payload, _, signature = token[len(PREFIX):].partition(".")
    if not payload.isascii() or not signature.isascii():
        return None
    expected = _signature(payload)
    if not expected or not hmac.compare_digest(expected, signature):
        return None
    try:
        principal, conversation_id, expires = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError, TypeError):
        return None
    if (now if now is not None else time.time()) >= expires:
        return None
    from engine.auth import API_PRINCIPAL_PREFIX
    if principal not in {API_PRINCIPAL_PREFIX + name for name in config.api_key_hashes().values()}:
        return None
    return principal, conversation_id


def principal_for(token, conversation_id) -> str | None:
    """The principal ``token`` opens ``conversation_id`` as, or None: a request that names no conversation, or another
    one, is not the token's."""
    claims = _claims(token)
    return claims[0] if claims and conversation_id and claims[1] == conversation_id else None


def conversation_of(token) -> str | None:
    """The conversation a valid token opens, for a request that names none (the starter questions)."""
    claims = _claims(token)
    return claims[1] if claims else None
