from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pheasant.persistence import workspace_scope

KEY_FILE = "credential.key"
SEAL_PREFIX = "v1."
ENVELOPE_PREFIX = "v2."
PREVIOUS_KEYS_ENV = "PHEASANT_CREDENTIAL_KEY_PREVIOUS"
STATUSES = ("connected", "pending")
PENDING_PREFIX = "__pending__:"


class VaultUnavailable(RuntimeError): ...


class SealedUnderAnotherKey(VaultUnavailable): ...


@dataclass(frozen=True)
class VaultKey:
    key: bytes
    source: str
    previous: tuple[VaultKey, ...] = ()

    def named(self, key_id: str | None) -> VaultKey:
        return next((key for key in self.previous if key.key_id == key_id), self)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(b"pheasant-connection-key:" + self.key).hexdigest()[:12]


@dataclass
class Connection:
    name: str
    provider: str
    method: str
    status: str
    details: dict[str, Any] = field(default_factory=dict)
    key_id: str | None = None
    sealed: str | None = None
    created_at: str = ""
    updated_at: str = ""
    created_by: str | None = None
    check: dict[str, Any] | None = None
    workspace_id: str = ""
    record_id: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "method": self.method,
            "status": self.status,
            "details": dict(self.details),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "created_by": self.created_by,
            "check": dict(self.check) if self.check else None,
        }


def _previous_keys() -> tuple[VaultKey, ...]:
    held = os.environ.get(PREVIOUS_KEYS_ENV, "").replace("\n", ",").split(",")
    return tuple(
        VaultKey(hashlib.sha256(text.encode("utf-8")).digest(), "previous")
        for text in (part.strip() for part in held)
        if text
    )


def resolve_key(settings: Any, state_path: Path | str | None, *, create: bool) -> VaultKey:
    return replace(_resolve_key(settings, state_path, create=create), previous=_previous_keys())


def _resolve_key(settings: Any, state_path: Path | str | None, *, create: bool) -> VaultKey:
    env_name = str(getattr(settings, "key_env", "") or "PHEASANT_CREDENTIAL_KEY")
    value = os.environ.get(env_name, "").strip()
    if value:
        return VaultKey(hashlib.sha256(value.encode("utf-8")).digest(), "environment")
    if state_path is not None:
        path = Path(state_path) / KEY_FILE
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return VaultKey(hashlib.sha256(text.encode("utf-8")).digest(), "file")
        if create and bool(getattr(settings, "generate_key_file", True)):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                token = secrets.token_hex(32)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(token + "\n")
                return VaultKey(hashlib.sha256(token.encode("utf-8")).digest(), "file")
            except FileExistsError:
                return _resolve_key(settings, state_path, create=False)
            except OSError:
                pass
    raise VaultUnavailable(
        f"no key to seal connections with: set {env_name} on this process (any long "
        "random string; the api and the indexer need the same value), or run where "
        "/state is writable so one is generated"
    )


def _aad(name: str, provider: str) -> bytes:
    return f"pheasant-connection:{name}:{provider}".encode()


def seal(key: VaultKey, name: str, provider: str, secret: dict[str, Any]) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    body = AESGCM(key.key).encrypt(
        nonce, json.dumps(secret, sort_keys=True).encode("utf-8"), _aad(name, provider)
    )
    return SEAL_PREFIX + base64.urlsafe_b64encode(nonce + body).decode("ascii")


def _envelope_aad(row: Connection, key_id: str) -> bytes:
    return json.dumps(
        ["pheasant-connection", 2, row.workspace_id, row.provider, row.record_id, key_id]
    ).encode("utf-8")


def seal_for(key: VaultKey, row: Connection, secret: dict[str, Any], *, version: int) -> str:
    if version < 2 or not row.workspace_id or not row.record_id:
        return seal(key, row.name, row.provider, secret)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    wrapping = secrets.token_bytes(12)
    nonce = secrets.token_bytes(12)
    data_key = AESGCM.generate_key(bit_length=256)
    bound = _envelope_aad(row, key.key_id)
    wrapped = AESGCM(key.key).encrypt(wrapping, data_key, bound)
    body = AESGCM(data_key).encrypt(
        nonce, json.dumps(secret, sort_keys=True).encode("utf-8"), bound
    )
    parts = (wrapping + wrapped, nonce + body)
    encoded = ".".join(base64.urlsafe_b64encode(part).decode("ascii") for part in parts)
    return f"{ENVELOPE_PREFIX}{key.key_id}.{encoded}"


def _open_envelope(key: VaultKey, row: Connection) -> dict[str, Any]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        key_id, wrapped_text, body_text = str(row.sealed)[len(ENVELOPE_PREFIX) :].split(".")
        wrapped = base64.urlsafe_b64decode(wrapped_text)
        body = base64.urlsafe_b64decode(body_text)
        holder = key.named(key_id)
        bound = _envelope_aad(row, key_id)
        data_key = AESGCM(holder.key).decrypt(wrapped[:12], wrapped[12:], bound)
        return json.loads(AESGCM(data_key).decrypt(body[:12], body[12:], bound))
    except (InvalidTag, ValueError) as exc:
        raise SealedUnderAnotherKey(
            f"connection {row.name!r} does not open here: it was sealed under another key "
            f"({row.key_id or 'unknown'}; this process holds {key.key_id}) or for another "
            "company or record. Give this process the same PHEASANT_CREDENTIAL_KEY, or connect "
            "the account again"
        ) from exc


def unseal(key: VaultKey, connection: Connection) -> dict[str, Any]:
    if (connection.sealed or "").startswith(ENVELOPE_PREFIX):
        return _open_envelope(key, connection)
    return _open_v1(key.named(connection.key_id), connection)


def _open_v1(key: VaultKey, connection: Connection) -> dict[str, Any]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    blob = connection.sealed or ""
    if not blob.startswith(SEAL_PREFIX):
        raise VaultUnavailable(f"connection {connection.name!r} holds no sealed secret")
    raw = base64.urlsafe_b64decode(blob[len(SEAL_PREFIX) :].encode("ascii"))
    try:
        plain = AESGCM(key.key).decrypt(
            raw[:12], raw[12:], _aad(connection.name, connection.provider)
        )
    except InvalidTag as exc:
        raise SealedUnderAnotherKey(
            f"connection {connection.name!r} was sealed under another key "
            f"({connection.key_id or 'unknown'}; this process holds {key.key_id}): give "
            "this process the same PHEASANT_CREDENTIAL_KEY, or connect the account again"
        ) from exc
    return json.loads(plain.decode("utf-8"))


def _row(row: Any) -> Connection:
    return Connection(
        name=row["name"],
        provider=row["provider"],
        method=row["method"],
        status=row["status"],
        details=json.loads(row["details_json"] or "{}"),
        key_id=row["key_id"],
        sealed=row["sealed"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        created_by=row["created_by"],
        check=json.loads(row["check_json"]) if row["check_json"] else None,
        workspace_id=str(row["workspace_id"] or ""),
        record_id=str(row["record_id"] or ""),
    )


def envelope_version_for(workspace_id: str, configured: int) -> int:
    if workspace_scope.REGION.enforced and workspace_id != workspace_scope.REGION.default_workspace:
        return 2
    return int(configured)


def reseal(state: Any, key: VaultKey) -> dict[str, Any]:
    moved: list[str] = []
    current: list[str] = []
    refused: list[dict[str, str]] = []
    for row in all_rows(state):
        if row.status != "connected":
            continue
        shown = f"{row.workspace_id}/{row.name}"
        if (row.sealed or "").startswith(ENVELOPE_PREFIX) and row.key_id == key.key_id:
            current.append(shown)
            continue
        try:
            secret = unseal(key, row)
        except VaultUnavailable as exc:
            refused.append({"connection": shown, "reason": str(exc)})
            continue
        fresh = replace(row, record_id=row.record_id or uuid.uuid4().hex)
        sealed = seal_for(key, fresh, secret, version=2)
        done = state.execute_returning(
            "UPDATE connections SET sealed=?, key_id=?, record_id=? "
            "WHERE workspace_id=? AND name=? AND sealed=? RETURNING name",
            (sealed, key.key_id, fresh.record_id, row.workspace_id, row.name, row.sealed),
        )
        if done:
            moved.append(shown)
        else:
            refused.append({"connection": shown, "reason": "it changed meanwhile; run again"})
    return {"resealed": moved, "already_current": current, "refused": refused}


def put(
    state: Any,
    *,
    key: VaultKey,
    name: str,
    provider: str,
    method: str,
    secret: dict[str, Any],
    details: dict[str, Any],
    now: str,
    created_by: str | None = None,
    status: str = "connected",
    oauth_state: str | None = None,
    check: dict[str, Any] | None = None,
    envelope_version: int = 1,
) -> Connection:
    if status not in STATUSES:
        raise ValueError(f"unknown connection status: {status}")
    owner = workspace_scope.workspace()
    record_id = uuid.uuid4().hex
    blank = Connection(name, provider, method, status, workspace_id=owner, record_id=record_id)
    sealed = seal_for(key, blank, secret, version=envelope_version_for(owner, envelope_version))
    state.execute(
        """INSERT INTO connections(
            name, provider, method, status, sealed, key_id, details_json, oauth_state,
            created_at, updated_at, created_by, check_json, record_id, workspace_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, coalesce(?, pheasant_writer_workspace()))
        ON CONFLICT(workspace_id, name) DO UPDATE SET
            provider=excluded.provider, method=excluded.method, status=excluded.status,
            sealed=excluded.sealed, key_id=excluded.key_id,
            details_json=excluded.details_json, oauth_state=excluded.oauth_state,
            updated_at=excluded.updated_at, check_json=excluded.check_json,
            record_id=excluded.record_id, refresh_owner=NULL, refresh_until=NULL,
            refresh_state=NULL""",
        (
            name,
            provider,
            method,
            status,
            sealed,
            key.key_id,
            json.dumps(details, sort_keys=True),
            oauth_state,
            now,
            now,
            created_by,
            json.dumps(check, sort_keys=True) if check else None,
            record_id,
            workspace_scope.workspace() or None,
        ),
    )
    found = get(state, name)
    assert found is not None
    return found


def _mine() -> str:
    return " AND workspace_id=?" if workspace_scope.REGION.enforced else ""


def _owner() -> tuple[str, ...]:
    return (workspace_scope.workspace(),) if workspace_scope.REGION.enforced else ()


def record_check(state: Any, name: str, check: dict[str, Any], details: dict | None) -> None:
    if details is None:
        state.execute(
            f"UPDATE connections SET check_json=? WHERE name=?{_mine()}",
            (json.dumps(check, sort_keys=True), name, *_owner()),
        )
        return
    state.execute(
        f"UPDATE connections SET check_json=?, details_json=? WHERE name=?{_mine()}",
        (json.dumps(check, sort_keys=True), json.dumps(details, sort_keys=True), name, *_owner()),
    )


def get(state: Any, name: str) -> Connection | None:
    rows = state.rows(f"SELECT * FROM connections WHERE name=?{_mine()} LIMIT 1", (name, *_owner()))
    return _row(rows[0]) if rows else None


def rows_of(state: Any, workspace_id: str) -> list[Connection]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM connections WHERE workspace_id=? AND status='connected' ORDER BY name",
            (workspace_id,),
        )
    return [_row(row) for row in rows]


def claim_pending(state: Any, digest: str) -> Connection | None:
    with workspace_scope.pool():
        rows = state.execute_returning(
            "DELETE FROM connections WHERE oauth_state=? AND status='pending' RETURNING *",
            (digest,),
        )
    return _row(rows[0]) if rows else None


def get_exact(state: Any, name: str, workspace_id: str) -> Connection | None:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM connections WHERE name=? AND workspace_id=? AND status='connected'",
            (name, workspace_id),
        )
    return _row(rows[0]) if rows else None


def by_oauth_state(state: Any, digest: str) -> Connection | None:
    rows = state.rows("SELECT * FROM connections WHERE oauth_state=?", (digest,))
    return _row(rows[0]) if rows else None


def all_rows(state: Any) -> list[Connection]:
    return [_row(row) for row in state.rows("SELECT * FROM connections ORDER BY name")]


def delete(state: Any, name: str) -> bool:
    if get(state, name) is None:
        return False
    state.execute(f"DELETE FROM connections WHERE name=?{_mine()}", (name, *_owner()))
    return True


def delete_expired_pending(state: Any, before: str) -> None:
    state.execute(
        "DELETE FROM connections WHERE status='pending' AND updated_at < ?",
        (before,),
    )
