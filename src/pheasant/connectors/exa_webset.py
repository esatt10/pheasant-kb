from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from pheasant.connectors import exa_webset_render as render
from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    ItemNotModified,
    SourceConnector,
)

PAGE_SIZE = 100
MAX_PAGES = 1000


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class ExaWebsetConnector(SourceConnector):
    connector_type = "exa_webset"
    complete_listing = True

    def __init__(self, source: Any, state: Any) -> None:
        super().__init__(source, state)
        self._bytes: dict[str, bytes] = {}
        self._digest = ""
        self._info: dict[str, Any] = {}

    def _settings(self) -> Any:
        settings = self.source.exa_webset
        if settings is None:
            raise ConnectorUnavailable(
                f"source {self.source.name} names no Webset: set sources[].exa_webset.webset_id"
            )
        return settings

    def _web(self) -> Any:
        from pheasant.config.assistant_web import AssistantWebSettings

        assistant = getattr(self.region_config, "assistant", None)
        return getattr(assistant, "web", None) or AssistantWebSettings()

    def _kb(self) -> str:
        from pheasant.registry.kb_names import owner_of

        configured = str(getattr(self.region_config, "knowledge_base_id", "") or "")
        return owner_of(self.source.name, configured)

    def _workspace(self, kb: str) -> str:
        from pheasant.connections import resolve
        from pheasant.persistence import workspace_scope

        configured = str(getattr(self.region_config, "knowledge_base_id", "") or "")
        held = resolve.workspace_of(self.source)
        if held is not None:
            return held
        fallback = workspace_scope.REGION.default_workspace or configured or "default"
        if not kb or kb == configured:
            return fallback
        with workspace_scope.pool():
            rows = self.state.rows(
                "SELECT workspace_id FROM knowledge_base_lifecycle WHERE kb_id=?", (kb,)
            )
        return str(rows[0]["workspace_id"] or fallback) if rows else fallback

    def _client(self) -> Any:
        from pheasant.connections import resolve
        from pheasant.web import exa_ledger

        web = self._web()
        kb = self._kb()
        workspace = self._workspace(kb)
        connection = self.source.connector.connection or web.exa_connection
        key = resolve.exact_secret(connection, workspace)
        with resolve.for_source(self.source):
            customer = resolve.is_customer()
        if not key and self.source.connector.api_key_env and not customer:
            key = os.environ.get(self.source.connector.api_key_env) or None
        if not key:
            raise ConnectorUnavailable(
                "Exa is not connected in this workspace: an Admin adds the key under "
                f"Sources > Connections > Exa (connection '{connection}')"
            )
        return exa_ledger.client(
            self.state,
            key,
            web,
            workspace=workspace,
            kb_id=kb,
            feature="webset_sync",
            connection=connection,
            caller="sync",
        )

    def _fetch(self, webset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        from pheasant.web.exa import ExaError

        client = self._client()
        try:
            definition = client.webset(webset_id)
            items: list[dict[str, Any]] = []
            cursor: str | None = None
            seen: set[str] = set()
            for _ in range(MAX_PAGES):
                page = client.webset_items(webset_id, cursor=cursor, limit=PAGE_SIZE)
                items += [i for i in page.get("data") or [] if isinstance(i, dict) and i.get("id")]
                cursor = str(page.get("nextCursor") or "") or None
                if not page.get("hasMore") or cursor is None or cursor in seen:
                    break
                seen.add(cursor)
        except (ExaError, ValueError) as exc:
            raise ConnectorUnavailable(f"Exa Webset {webset_id} unavailable: {exc}") from exc
        unique: dict[str, dict[str, Any]] = {}
        for item in items:
            unique.setdefault(str(item["id"]), item)
        return definition, list(unique.values())

    def _put(self, relative: str, content: bytes, metadata: dict[str, Any]) -> ConnectorItem:
        sha = _digest(content)
        meta = dict(metadata)
        if relative.endswith(".csv"):
            stored = self.media_store.put(sha, ".csv", content) if self.media_store else None
            if stored is not None:
                meta["path"] = str(stored)
        self._bytes[relative] = content
        return ConnectorItem(
            identity=f"exa_webset:{self.source.name}:{meta.get('exa_item_id') or relative}",
            relative_path=relative,
            uri=f"exa-webset://{self._settings().webset_id}/{relative}",
            mime_type="text/csv" if relative.endswith(".csv") else "text/markdown",
            size_bytes=len(content),
            sha256=sha,
            mtime=meta.get("updated_at") or None,
            metadata=meta,
        )

    def list_items(self) -> list[ConnectorItem]:
        settings = self._settings()
        definition, items = self._fetch(settings.webset_id)
        contacts = bool(settings.contact_enrichments)
        self._bytes = {}
        self._digest = _digest(
            json.dumps(
                [definition, settings.model_dump(mode="json")], sort_keys=True, default=str
            ).encode()
        )
        listed: list[ConnectorItem] = []
        paths: set[str] = set()
        for item in items:
            relative = render.item_path(item)
            if relative in paths:
                relative = relative[:-3] + f"-{render.slug(item['id'])}.md"
            paths.add(relative)
            document = render.item_document(
                item, definition, webset_id=settings.webset_id, contacts=contacts
            )
            listed.append(
                self._put(
                    relative,
                    document.encode("utf-8"),
                    {
                        "exa_item_id": str(item["id"]),
                        "updated_at": str(item.get("updatedAt") or ""),
                    },
                )
            )
        newest = max((str(i.get("updatedAt") or "") for i in items), default="")
        header, rows, info = render.table(items, definition, contacts=contacts)
        tables = [(f"table/{settings.table_name}.csv", render.csv_bytes(header, rows))]
        if settings.evidence:
            tables.append(
                ("table/evidence.csv", render.csv_bytes(*render.evidence_table(items, info)))
            )
            tables.append(
                ("table/references.csv", render.csv_bytes(*render.references_table(items, info)))
            )
        schema = render.schema_document(
            definition,
            info,
            webset_id=settings.webset_id,
            table_name=settings.table_name,
            evidence=settings.evidence,
        )
        tables.append(("table/schema.md", schema.encode("utf-8")))
        for relative, content in tables:
            listed.append(
                self._put(relative, content, {"exa_table": relative, "updated_at": newest})
            )
        self._info = {
            "max_updated": newest or None,
            "item_count": len(items),
            "truncated_rows": info["truncated_rows"],
            "dropped_columns": info["dropped_columns"],
        }
        return listed

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        content = self._bytes.get(item.relative_path)
        if content is None:
            raise ConnectorUnavailable(f"{item.relative_path} was not listed in this sync")
        ident = item.metadata.get("exa_item_id")
        previous = self._previous_cursor or {}
        if (
            ident
            and self.sync_mode == "incremental"
            and previous.get("definition_digest") == self._digest
            and (previous.get("item_versions") or {}).get(ident) == item.metadata.get("updated_at")
            and (previous.get("item_shas") or {}).get(ident) == item.sha256
        ):
            raise ItemNotModified(item.relative_path)
        return ConnectorPayload(
            item=item,
            content=content,
            mime_type=item.mime_type,
            size_bytes=len(content),
            sha256=item.sha256,
            mtime=item.mtime,
            metadata=dict(item.metadata),
        )

    def checkpoint_from_items(
        self, items: list[ConnectorItem]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        versions = {
            str(i.metadata["exa_item_id"]): str(i.metadata.get("updated_at") or "")
            for i in items
            if i.metadata.get("exa_item_id")
        }
        shas = {
            str(i.metadata["exa_item_id"]): i.sha256 for i in items if i.metadata.get("exa_item_id")
        }
        cursor = {"item_versions": versions, "item_shas": shas, "definition_digest": self._digest}
        info = self._info
        watermark = {
            "max_updated": info.get("max_updated"),
            "item_count": info.get("item_count", len(versions)),
            "truncated_rows": info.get("truncated_rows", 0),
            "dropped_columns": info.get("dropped_columns", []),
        }
        return cursor, watermark
