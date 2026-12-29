"""Firebase token verification and stable storage-principal resolution.

`verified_identity` only verifies the token, and the chat service authenticates with it alone: that
service has no database. `_verify_principal` is the engine's: it also maps the identity to the
Postgres owner, which is derived once from verified claims and then kept immutable, so existing Google
users retain their Google subject. The RTDB trace key and the dataset-attestation key are the verified
Firebase UID, which both services derive from the same token. Neither key is client-selectable.

An API key (API_KEY_PREFIX, the OpenAI-compatible chat completions: orchestrator/openai_api.py) verifies against the
hashes the deployment configures (engine.config.api_key_hashes) as the principal API_PRINCIPAL_PREFIX + its name, in
both services alike: the chat service checks it, then passes it to the engine as a browser passes its token.

A page token (engine/page_token.py) verifies as the principal of the API key it was made for, on the one conversation it
names alone: a handler that serves an embedded page passes the ``conversation`` its request names, and everywhere else the
token is nobody's.

Non-prod bypass: AUTH_TEST_SUB -> fixed sub, skips token verification (test-only).
"""
from __future__ import annotations

import hashlib
import hmac

from engine import page_token
from engine.config import api_key_hashes, auth_test_sub

_FB_AUTH = None
API_KEY_PREFIX = "pr_"          # a Prereasoner API key; a Firebase ID token is a JWT and never starts so
API_PRINCIPAL_PREFIX = "api:"   # the principal an API key verifies as: "api:" + the key's configured name


def api_key_principal(token):
    """The principal an API key verifies as, or None: the key's sha256 compared with each configured hash in
    constant time."""
    if not isinstance(token, str) or not token.startswith(API_KEY_PREFIX):
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    found = None
    for known, name in api_key_hashes().items():
        if hmac.compare_digest(known, digest):
            found = name
    return f"{API_PRINCIPAL_PREFIX}{found}" if found else None


def is_api_principal(user_id) -> bool:
    return isinstance(user_id, str) and user_id.startswith(API_PRINCIPAL_PREFIX)


def verified_identity(token, conversation=None):
    """Verify a Firebase ID token, an API key or, on the ``conversation`` the request names, a page token; return
    (firebase_uid, google_sub) or (None, None). No database. An API key's identity is its principal, with no Google
    subject, and a page's is its key's."""
    test = auth_test_sub()
    if test:
        return test, test
    if not token:
        return None, None
    if isinstance(token, str) and token.startswith(API_KEY_PREFIX):
        principal = api_key_principal(token)
        return (principal, None) if principal else (None, None)
    if page_token.is_page_token(token):
        principal = page_token.principal_for(token, conversation)
        return (principal, None) if principal else (None, None)
    global _FB_AUTH
    if _FB_AUTH is None:
        import firebase_admin
        from firebase_admin import auth as fb_auth
        try:
            firebase_admin.get_app()
        except ValueError:
            from engine.trace import ensure_app          # ADC creds + the RTDB databaseURL (the trace stream)
            ensure_app()                                  # one app for both auth and the reasoning-trace stream
        _FB_AUTH = fb_auth
    try:
        dec = _FB_AUTH.verify_id_token(token)
    except Exception:                                    # noqa: BLE001
        return None, None
    uid = dec.get("uid")
    if not uid:
        return None, None
    ident = (dec.get("firebase") or {}).get("identities") or {}
    g = ident.get("google.com") or []
    return str(uid), (str(g[0]) if g else None)


def _verify_principal(token, conversation=None):
    """Verify a request's token (verified_identity); return (storage_principal, firebase_uid) or (None, None).
    Existing Google users retain their Google subject as the storage principal; users without a Google
    identity use a server-recorded Firebase UID mapping. RTDB remains keyed by the verified Firebase UID.
    Engine only: the mapping lives in Postgres."""
    test = auth_test_sub()
    if test:
        return test, test
    uid, google_sub = verified_identity(token, conversation)
    if not uid:
        return None, None
    return _storage_principal(uid, google_sub), uid


def _storage_principal(firebase_uid, google_sub):
    """Keep database ownership stable when a user adds or removes a sign-in provider.

    Existing Google accounts keep their historical Google subject. New accounts without a Google
    identity use their Firebase UID. Once recorded, the mapping is immutable for that Firebase UID.
    RTDB remains keyed by the verified Firebase UID, independently of this database subject.
    """
    from engine.pg import _pg

    fallback = google_sub or firebase_uid
    conn = _pg()
    try:
        cur = conn.cursor()
        # Without a conflict target every unique key absorbs the insert: a new account's first two requests
        # (the master lookup and the conversation sync) once raced, and the second collided on principal_id,
        # which a target of firebase_uid alone does not cover, and answered 500 (2026-10-08).
        cur.execute(
            'INSERT INTO "chat"."auth_principal" (firebase_uid, principal_id) '
            'VALUES (%s, %s) ON CONFLICT DO NOTHING',
            (firebase_uid, fallback),
        )
        cur.execute(
            'SELECT principal_id FROM "chat"."auth_principal" WHERE firebase_uid = %s',
            (firebase_uid,),
        )
        row = cur.fetchone()
        if not row or not row[0]:
            raise RuntimeError("account principal mapping is unavailable")
        conn.commit()
        return str(row[0])
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _bearer(headers, body):
    h = headers.get("Authorization") or headers.get("authorization") or ""
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return (body or {}).get("idToken")
