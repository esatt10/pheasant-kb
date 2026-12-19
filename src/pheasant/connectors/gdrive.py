"""Google Drive connector (Product Framework Step 31.3) — SDK plugin.

Indexes the text-bearing files a Drive OAuth token can see (Drive API v3):
listing via ``GET /files`` with ``pageToken`` pagination, content via
``files/{id}/export`` for Google-native docs (exported as plain text) or
``files/{id}?alt=media`` for stored text files. Deterministic: content is
returned byte-for-byte from the API; no transformation beyond a stable
title header. Incremental: ``item.sha256`` is a ``(file_id, modifiedTime,
md5Checksum)`` version proxy for the engine's pre-read skip, and the
per-file cursor lets ``read_item`` raise :class:`ItemNotModified` for
unchanged files. Token from the source's Drive connection (a sign-in,
refreshed as it expires, or a service account), else ``connector.api_key_env``
(default ``GDRIVE_TOKEN``). ACL capture (Phase 32 reserved): ``metadata["acl"]``
carries owner emails + the ``shared`` flag.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    ItemNotModified,
    SourceConnector,
)

DEFAULT_BASE_URL = "https://www.googleapis.com/drive/v3"
DEFAULT_TOKEN_ENV = "GDRIVE_TOKEN"
PAGE_SIZE = 100
LIST_FIELDS = (
    "nextPageToken,files(id,name,mimeType,modifiedTime,createdTime,md5Checksum,shared,"
    "owners(emailAddress,displayName),lastModifyingUser(emailAddress,displayName),"
    "permissions(type,emailAddress,domain,role,deleted),webViewLink)"
)
EXPORTABLE = {"application/vnd.google-apps.document": "text/plain"}
TEXT_MIMES = {"text/plain", "text/markdown", "text/csv", "text/html", "application/json"}


def _gdrive_request(url: str, token: str, timeout: int, *, raw: bool = False) -> Any:
    """One Drive API GET; module-level so tests monkeypatch it."""
    request = Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read()
    except HTTPError as exc:  # pragma: no cover - exercised via fakes
        raise ConnectorUnavailable(f"Drive API {exc.code} for {url}: {exc.reason}") from exc
    return body if raw else json.loads(body.decode("utf-8"))


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:60] or "untitled"


class GDriveConnector(SourceConnector):
    connector_type = "gdrive"
    complete_listing = True  # pages through every non-trashed file

    def _token(self) -> str:
        """The source's connection, else ``$api_key_env``, else the one Drive sign-in.

        A connection (``connector.connection``) is a sign-in, a service account
        or a pasted token, and a sign-in is refreshed here when it runs out --
        which is what an access token in a variable could never do.
        """

        import os

        from pheasant import connections
        from pheasant.connections import google

        try:
            name = connections.source_connection(self.source)
            if name:
                _, secret = connections.named(name, providers_allowed=("google_drive",))
                return google.access_token_for(secret)
            env_name = self.source.connector.api_key_env or DEFAULT_TOKEN_ENV
            token = os.environ.get(env_name) or connections.secret(env_name)
            if token:
                return token
            row = connections.ambient("google_drive")
            if row is not None:
                return google.access_token_for(connections.resolve.opened(row))
        except (connections.ConnectionUnavailable, google.GoogleAuthError) as exc:
            raise ConnectorUnavailable(f"gdrive source {self.source.name}: {exc}") from exc
        raise ConnectorUnavailable(
            f"gdrive connector for source {self.source.name} needs a Google Drive "
            f"connection (Sources > Connect > Google Drive) or an OAuth access token in "
            f"${env_name}"
        )

    def _base_url(self) -> str:
        return (self.source.connector.api_endpoint or DEFAULT_BASE_URL).rstrip("/")

    def list_items(self) -> list[ConnectorItem]:
        import os

        from pheasant.connectors import gdrive_delta

        base = self._base_url()
        token_val = self._token()
        timeout = self.source.connector.request_timeout_seconds
        self._delta_token: str | None = None
        self._delta_checked_at: str | None = None
        self._delta_files: dict[str, dict[str, Any]] | None = None
        files: list[dict[str, Any]] | None = None

        if (
            os.environ.get("PHEASANT_GDRIVE_DELTA", "1") != "0"
            and self.sync_mode == "incremental"
            and self._previous_cursor
            and (self._previous_cursor.get("changes_page_token"))
        ):
            stage_key = f"gdrive-delta-stage:{self.source.name}"
            raw_stage = (
                self.state.get_fingerprint(stage_key)
                if getattr(self, "state", None) is not None
                else None
            )
            stage = json.loads(raw_stage) if raw_stage else None

            def _save_stage(value: dict[str, Any] | None) -> None:
                if value is not None and getattr(self, "state", None) is not None:
                    self.state.set_fingerprint(
                        stage_key, "gdrive-delta-v1", json.dumps(value, sort_keys=True)
                    )

            try:
                delta = gdrive_delta.collect(
                    _gdrive_request,
                    base,
                    token_val,
                    timeout,
                    {
                        "page_token": self._previous_cursor.get("changes_page_token"),
                        "files": self._previous_cursor.get("delta_files") or {},
                    },
                    stage,
                    _save_stage,
                )
                if not delta.get("requires_reconcile"):
                    self._delta_token = delta.get("page_token")
                    self._delta_checked_at = delta.get("checked_at")
                    self._delta_files = delta.get("files") or {}
                    files = list(self._delta_files.values())
            except ConnectorUnavailable:
                files = None

        if files is None:
            files = []
            page_token: str | None = None
            while True:
                params = {"pageSize": PAGE_SIZE, "fields": LIST_FIELDS, "q": "trashed = false"}
                if page_token:
                    params["pageToken"] = page_token
                result = _gdrive_request(
                    f"{base}/files?{urlencode(params)}",
                    token_val,
                    timeout,
                )
                files.extend(result.get("files", []))
                page_token = result.get("nextPageToken")
                if not page_token:
                    break
            if os.environ.get("PHEASANT_GDRIVE_DELTA", "1") != "0":
                self._delta_token = gdrive_delta.fetch_start_token(
                    _gdrive_request, base, token_val, timeout
                )
                self._delta_files = {str(f.get("id")): f for f in files if f.get("id")}
                from datetime import UTC, datetime

                self._delta_checked_at = datetime.now(UTC).isoformat()

        items: list[ConnectorItem] = []
        for file in sorted(files, key=lambda f: str(f.get("id"))):
            mime = str(file.get("mimeType") or "")
            if mime not in EXPORTABLE and mime not in TEXT_MIMES:
                continue
            file_id = str(file.get("id"))
            modified = str(file.get("modifiedTime") or "")
            checksum = str(file.get("md5Checksum") or "")
            name = str(file.get("name") or "untitled")
            suffix = ".md" if mime in EXPORTABLE else ".txt"
            relative = f"{_slug(name)}-{file_id[:8]}{suffix}"
            if not self._allows_relative_path(relative):
                continue
            items.append(
                ConnectorItem(
                    identity=f"gdrive:{self.source.name}:{file_id}",
                    relative_path=relative,
                    uri=str(file.get("webViewLink") or f"gdrive://{file_id}"),
                    mime_type="text/markdown" if mime in EXPORTABLE else mime,
                    sha256=hashlib.sha256(f"{file_id}:{modified}:{checksum}".encode()).hexdigest(),
                    mtime=modified or None,
                    etag=modified or None,
                    metadata={
                        "file_id": file_id,
                        "title": name,
                        "source_mime": mime,
                        "modified_time": modified,
                        # Phase 32 ACL capture (reserved).
                        "acl": _drive_acl(file),
                        # Who owns and last edited it in Drive (`sync/provenance.py`).
                        "origin": {
                            "owners": file.get("owners") or [],
                            "modified_by": file.get("lastModifyingUser"),
                            "created_at": file.get("createdTime"),
                            "modified_at": modified or None,
                            "url": file.get("webViewLink"),
                        },
                    },
                )
            )
        return items

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        file_id = str(item.metadata["file_id"])
        if self.sync_mode == "incremental" and self._previous_cursor:
            previous = (self._previous_cursor.get("file_versions") or {}).get(file_id)
            if previous and previous == item.metadata.get("modified_time"):
                raise ItemNotModified(f"drive file {file_id} unchanged since {previous}")
        source_mime = str(item.metadata.get("source_mime") or "")
        base = self._base_url()
        if source_mime in EXPORTABLE:
            url = f"{base}/files/{quote(file_id)}/export?mimeType={quote(EXPORTABLE[source_mime])}"
        else:
            url = f"{base}/files/{quote(file_id)}?alt=media"
        body = _gdrive_request(
            url, self._token(), self.source.connector.request_timeout_seconds, raw=True
        )
        header = f"# {item.metadata.get('title', 'untitled')}\n\n".encode()
        content = header + bytes(body)
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=item.mime_type,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            mtime=item.mtime,
            metadata=dict(item.metadata),
        )

    def checkpoint_from_items(
        self, items: list[ConnectorItem]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        versions = {
            str(item.metadata["file_id"]): str(item.metadata.get("modified_time") or "")
            for item in items
        }
        newest = max(versions.values(), default="")
        cursor: dict[str, Any] = {"file_versions": versions}
        watermark: dict[str, Any] = {"max_modified": newest, "file_count": len(items)}
        if getattr(self, "_delta_token", None):
            cursor["changes_page_token"] = self._delta_token
            if getattr(self, "_delta_files", None) is not None:
                cursor["delta_files"] = self._delta_files
            watermark["delta"] = {
                "mode": "changes_api",
                "last_provider_check_at": getattr(self, "_delta_checked_at", None),
            }
        return cursor, watermark


def _drive_acl(file: dict[str, Any]) -> dict[str, Any]:
    """A Drive file's owners and sharing, as its ACL metadata.

    ``permissions`` (Team ready) is who the file is shared with, which answers
    follow under ``security.acl_enforced``. Drive returns it only to a caller
    who may see sharing, so it is kept only when Drive sent it: absent means
    unknown, never "shared with nobody".
    """

    acl: dict[str, Any] = {
        "owners": [
            str(o.get("emailAddress")) for o in file.get("owners") or [] if o.get("emailAddress")
        ],
        "shared": bool(file.get("shared")),
    }
    if "permissions" in file:
        acl["permissions"] = [
            {
                key: str(grant[key])
                for key in ("type", "emailAddress", "domain", "role")
                if grant.get(key)
            }
            for grant in file.get("permissions") or []
            if not grant.get("deleted")
        ]
    return acl
