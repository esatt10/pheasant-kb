from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from pheasant.packs import container, layers, versions
from pheasant.packs.documents import safe_path, to_parsed
from pheasant.packs.faults import PackFault, Unverified
from pheasant.sync.connectors import (
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    SourceConnector,
)

logger = logging.getLogger(__name__)

OPEN_DIR = "packs/open"
_CHECKED: set[str] = set()


def opened_folder(config: Any, digest: str) -> Path:
    return Path(config.pheasant.exports_path) / OPEN_DIR / digest


def stored_file(workspace: str, digest: str) -> str:
    return f"{container.digest_of(workspace.encode('utf-8'))[:16]}/{digest}"


def load(folder: Path, digest: str) -> dict[str, Any]:
    try:
        raw = (folder / container.MANIFEST).read_bytes()
    except OSError as exc:
        raise ConnectorUnavailable(f"the opened pack {digest[:12]} is no longer here") from exc
    if container.digest_of(raw) != digest:
        raise Unverified(container.MANIFEST, "it is not the manifest that was opened")
    manifest = container.parse_manifest(raw)
    local = versions.local_layers(folder)
    held = container.canonical(sorted(local)) if local is not None else b""
    stamp = container.digest_of(held + b"".join(_entry(e) for e in (local or {}).values()))
    key = f"{folder}\0{digest}\0{stamp}"
    if key not in _CHECKED:
        for name, entry in (container.layers_of(manifest) if local is None else local).items():
            path = folder / name
            if not path.is_file() and entry.get("optional"):
                continue
            if not path.is_file() or container.file_digest(path) != (
                entry["sha256"],
                int(entry["bytes"]),
            ):
                raise Unverified(name, "its content does not match its digest")
        _CHECKED.add(key)
    return manifest


def _entry(entry: dict[str, Any]) -> bytes:
    return container.canonical(entry)


class PackConnector(SourceConnector):
    connector_type = "pack"
    complete_listing = True
    empty_listing_is_true = True

    def __init__(self, source: Any, state: Any) -> None:
        super().__init__(source, state)
        self._layers: layers.LayerReader | None = None
        self._documents: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    @property
    def folder(self) -> Path:
        return opened_folder(self.region_config, self.source.pack.file or self.source.pack.digest)

    def _opened(self) -> dict[str, Any]:
        rows = self.state.rows(
            "SELECT detail_json FROM opened_packs WHERE digest=? ORDER BY opened_at DESC",
            (self.source.pack.digest,),
        )
        prefix = self.source.name.split("~", 1)[0]
        held = [json.loads(row["detail_json"] or "{}") for row in rows]
        return next((h for h in held if h.get("knowledge_base") == prefix), {})

    def attach_engine(self, engine: Any) -> None:
        if engine.vectors is None:
            return
        opened = self._opened()
        apart = opened.get("index") == "pack"
        engine.vectors.hold(self.source.name, apart)
        if not apart:
            offer_vectors(engine, self.source, opened)

    def list_items(self) -> list[ConnectorItem]:
        try:
            manifest = load(self.folder, self.source.pack.digest)
            self._layers = layers.LayerReader(self.folder)
            rows = self._layers.documents(self.source.pack.key)
        except PackFault as fault:
            raise ConnectorUnavailable(str(fault)) from fault
        opened = self._opened()
        lists_apply = bool(opened.get("access_lists"))
        withdrawn = versions.withdrawn(manifest, opened.get("redacted") or [])
        series = str((manifest.get("series") or {}).get("id") or "")
        items = []
        for row in rows:
            path = safe_path(row["path"])
            if withdrawn and versions.document_key(series, row["source"], path) in withdrawn:
                continue
            acl = json.loads(row["acl"]) if row.get("acl") else None
            if acl is not None and not lists_apply:
                continue
            self._documents[path] = row
            items.append(
                ConnectorItem(
                    identity=path,
                    relative_path=path,
                    uri=row.get("address") or f"pack:{self.source.pack.digest}/{path}",
                    mime_type=row.get("mime_type"),
                    size_bytes=int(row.get("size_bytes") or 0),
                    sha256=row["sha256"],
                    mtime=row.get("mtime"),
                    metadata={
                        **({"acl": acl} if acl else {}),
                        **({"url": row["address"]} if row.get("address") else {}),
                        "origin": {"url": row.get("address")},
                    },
                )
            )
        return items

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        return ConnectorPayload(
            item=item,
            content=b"",
            mime_type=item.mime_type,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            mtime=item.mtime,
        )

    def parsed_item(self, item: ConnectorItem) -> Any:
        row = self._documents[item.relative_path]
        with self._lock:
            chunks = self._layers.chunks(int(row["n"])) if self._layers else []
        return to_parsed(self.source.name, row, chunks)


def offer_vectors(engine: Any, source: Any, opened: dict[str, Any]) -> None:
    folder = opened_folder(engine.config, source.pack.file or source.pack.digest)
    try:
        manifest = load(folder, source.pack.digest)
        space = usable_space(manifest, opened, engine.config.search.embeddings)
        if space is not None:
            engine.vectors.offer(source.name, layers.VectorReader(folder, space).get)
    except (OSError, PackFault, ConnectorUnavailable):
        logger.warning("%s: the pack's vectors are not used", source.name, exc_info=True)


def usable_space(
    manifest: dict[str, Any], opened: dict[str, Any], embeddings: Any
) -> dict[str, Any] | None:
    checked = opened.get("vectors_checked_with")
    if not checked or checked != model_of(embeddings):
        return None
    wanted = opened.get("vector_layer")
    return next(
        (space for space in manifest.get("spaces") or [] if space.get("layer") == wanted), None
    )


def model_of(embeddings: Any) -> list[Any]:
    return [str(embeddings.provider), str(embeddings.model), embeddings.dimensions]
