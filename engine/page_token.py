"""The token that opens one chat of an API key's in the web app's own page (``/embed/<conversation id>``).

A site that keeps a table of its own (a form's responses) sends it with its API key (orchestrator/openai_api.py
``session_id``) and shows the chat over it in a frame: the web app's workbook page, its sheets, steps and answers, for a
person who has no account here. Its server asks for a page token with the API key and gives the browser the token, never
the key.

A token names the key's principal, ONE conversation and the second it ends, signed under the secret the engine and the
chat service share (DATASET_ATTESTATION_KEY, a key of its own derived from it). It opens nothing by itself: a handler
that serves a page says which conversation its request names (engine/auth.py ``verified_identity``), and a token of
another conversation, an expired one, one whose API key the deployment has dropped or replaced, or one brought to any
other route verifies as nobody.

A page reads its chat from the engine itself, and asks through the chat service alone, which counts what it answers for
the key (engine/api_usage.py): the engine takes a page's question, its kept turn and its count only with the chat
service's word beside the token (``HEADER``), which no browser is given.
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
HEADER = "X-Prereasoner-Page"


def is_page_token(token) -> bool:
    return isinstance(token, str) and token.startswith(PREFIX)


def _signed(purpose: bytes, words: str) -> str | None:
    secret = dataset_attestation.shared_key()
    if secret is None:
        return None
    return hmac.new(hmac.new(secret, purpose, hashlib.sha256).digest(), words.encode("ascii"), hashlib.sha256).hexdigest()


def _signature(payload: str, key_hash: str) -> str | None:
    """Over the hash of the API key that asked for the page too: a key replaced under its name ends the pages of the old
    one."""
    return _signed(b"prereasoner page token", f"{payload}.{key_hash}")


def service_word(token: str) -> str | None:
    """The chat service's word that it asks for the page of ``token`` (``HEADER``)."""
    return _signed(b"prereasoner page asked", token)


def asked_by_service(token, word) -> bool:
    """Whether a request the engine answers a page only through the chat service came from it; true of any other token."""
    if not is_page_token(token):
        return True
    expected = service_word(token) if token.isascii() else None
    return bool(expected and isinstance(word, str) and word.isascii() and hmac.compare_digest(expected, word))


def mint(key: str, conversation_id: str, *, now: float | None = None) -> tuple[str, int] | None:
    """(the token that opens ``conversation_id`` as the principal of the API ``key``, the second it ends), or None where
    this runtime holds no secret to sign with or does not accept the key. The caller has checked that the conversation is
    the principal's."""
    from engine.auth import api_key_principal
    principal = api_key_principal(key)
    if principal is None:
        return None
    expires = int(now if now is not None else time.time()) + SECONDS
    claims = json.dumps([principal, conversation_id, expires], ensure_ascii=True, separators=(",", ":"))
    payload = base64.urlsafe_b64encode(claims.encode("ascii")).decode("ascii").rstrip("=")
    signature = _signature(payload, hashlib.sha256(key.encode("utf-8")).hexdigest())
    return (f"{PREFIX}{payload}.{signature}", expires) if signature else None


def _claims(token, now: float | None = None) -> tuple[str, str] | None:
    """(principal, conversation id) of a token this deployment signed, not yet ended, whose API key it still accepts."""
    if not is_page_token(token):
        return None
    payload, _, signature = token[len(PREFIX):].partition(".")
    if not payload.isascii() or not signature.isascii():
        return None
    from engine.auth import API_PRINCIPAL_PREFIX
    signed = set()
    for key_hash, name in config.api_key_hashes().items():
        expected = _signature(payload, key_hash)
        if expected and hmac.compare_digest(expected, signature):
            signed.add(API_PRINCIPAL_PREFIX + name)
    if not signed:
        return None
    try:
        principal, conversation_id, expires = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError, TypeError):
        return None
    if (now if now is not None else time.time()) >= expires:
        return None
    return (principal, conversation_id) if principal in signed else None


def principal_for(token, conversation_id) -> str | None:
    """The principal ``token`` opens ``conversation_id`` as, or None: a request that names no conversation, or another
    one, is not the token's."""
    claims = _claims(token)
    return claims[0] if claims and conversation_id and claims[1] == conversation_id else None


def conversation_of(token) -> str | None:
    """The conversation a valid token opens, for a request that names none (the starter questions)."""
    claims = _claims(token)
    return claims[1] if claims else None
