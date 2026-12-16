"""Opt-in local account bootstrap and password verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import auth_tokens

logger = logging.getLogger("pheasant.local_account")
SCOPE = "local-account:v1"
TENANT = "pheasant-local"


def enabled() -> bool:
    return os.environ.get("PHEASANT_LOCAL_ACCOUNTS") == "1"


def enrolled(state: Any) -> bool:
    return bool(state.get_fingerprint(SCOPE))


def bootstrap(state: Any) -> str:
    """Issue a short-lived setup credential; the CLI prints it only to a TTY."""
    if not enabled() or enrolled(state):
        raise ValueError("local enrollment unavailable")
    token, _ = auth_tokens.issue(state, kind="local_bootstrap", lifetime=timedelta(minutes=10))
    logger.info("local account bootstrap issued")
    return token


def enroll(state: Any, token: str, password: str) -> None:
    if not enabled() or not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("enrollment unavailable or password does not meet requirements")
    parts = auth_tokens.split(token)
    if not parts:
        raise ValueError("invalid enrollment credential")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()
    subject = secrets.token_hex(16)
    now = datetime.now(UTC).isoformat()
    with state.conn:
        state.conn.execute("SELECT pg_advisory_xact_lock(?)", (735501933,))
        existing = state.conn.execute(
            "SELECT 1 FROM sync_fingerprints WHERE scope=?", (SCOPE,)
        ).fetchone()
        row = state.conn.execute(
            "SELECT secret_hash,expires_at,revoked_at FROM auth_tokens"
            " WHERE id=? AND kind='local_bootstrap' FOR UPDATE",
            (parts[0],),
        ).fetchone()
        if (
            existing
            or not row
            or row["revoked_at"]
            or not row["expires_at"]
            or (datetime.fromisoformat(row["expires_at"]) <= datetime.now(UTC))
            or not hmac.compare_digest(
                row["secret_hash"], hashlib.sha256(parts[1].encode()).hexdigest()
            )
        ):
            raise ValueError("invalid enrollment credential")
        state.conn.execute("UPDATE auth_tokens SET revoked_at=? WHERE id=?", (now, parts[0]))
        state.conn.execute(
            "INSERT INTO sync_fingerprints(scope,fingerprint,updated_at) VALUES(?,?,?)",
            (SCOPE, json.dumps({"subject": subject, "salt": salt.hex(), "scrypt": digest}), now),
        )
    logger.info("local account enrolled subject=%s", subject)


def login(state: Any, password: str) -> str:
    if not enabled() or not isinstance(password, str) or len(password) > 256:
        raise ValueError("sign-in failed")
    raw = state.get_fingerprint(SCOPE)
    account = json.loads(raw) if raw else None
    salt = bytes.fromhex(account["salt"]) if account else bytes(16)
    check = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()
    if account is None or not hmac.compare_digest(check, account["scrypt"]):
        logger.warning("local account sign-in rejected")
        raise ValueError("sign-in failed")
    subject = account["subject"]
    credential, _ = auth_tokens.issue(
        state,
        kind="local_session",
        lifetime=timedelta(hours=8),
        principal=f"local:{subject}",
        subject=subject,
        roles=("Reader",),
        data={"tenant_id": TENANT, "permissions": ["knowledge.use", "keys.self"]},
    )
    logger.info("local account signed in subject=%s", subject)
    return credential
