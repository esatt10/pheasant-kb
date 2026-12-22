from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from itertools import islice
from typing import Any

from pheasant.config.loader import config_hash
from pheasant.config.schema import PheasantConfig, SourceConfig
from pheasant.ingestion.landing import owned_upload_directory
from pheasant.persistence.state_store import StateStore
from pheasant.sync.checkpoint_view import views as checkpoint_views
from pheasant.sync.health import health_by_source, scored_status

logger = logging.getLogger(__name__)


def now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SourceRegistry:
    def __init__(self, config: PheasantConfig, state: StateStore):
        self.config = config
        self.state = state

    def initialize(self) -> None:
        self.state.upsert_knowledge_base(
            self.config.knowledge_base_id,
            self.config.knowledge_base_name,
            self.config.pheasant.description,
            config_hash(self.config),
            now(),
        )
        for source in self.config.sources:
            if not self.state.source_removed(source.name):
                upload_dir = owned_upload_directory(
                    self.config.pheasant.state_path,
                    source.name,
                    source.type.value,
                    source.path,
                )
                if source.enabled and upload_dir is not None and not upload_dir.is_dir():
                    try:
                        upload_dir.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        logger.warning(
                            "could not create configured upload directory %s",
                            upload_dir,
                            exc_info=True,
                        )
                if upload_dir is not None and "**/*" not in source.include:
                    source.include = ["**/*"]
                self.register_source(source, revive=False)

    def register_source(self, source: SourceConfig, *, revive: bool = True) -> None:
        from pheasant.artifacts.migration import adopt_source
        from pheasant.registry.kb_names import invalidate, owner_of

        adopt_source(self.config, self.state, source)
        owner = owner_of(source.name, self.config.knowledge_base_id)
        if owner != self.config.knowledge_base_id and not self.state.rows(
            "SELECT 1 FROM knowledge_bases WHERE id=?", (owner,)
        ):
            raise ValueError(
                f"Source names starting '{owner}~' belong to knowledge base {owner!r}, "
                "which this region does not hold"
            )
        self.state.upsert_source(
            source.name,
            owner,
            source.name,
            source.type.value,
            str(source.path),
            source.enabled,
            source.model_dump(mode="json"),
            clear_removal=revive,
        )
        if revive:
            from pheasant.registry import source_owners

            source_owners.claim(self.state, source.name)
        invalidate()

    def install(self, source_payload: dict) -> SourceConfig:
        updated = PheasantConfig.model_validate({"sources": [source_payload]}).sources[0]
        self.register_source(updated)
        self._hold(updated)
        return updated

    def adopt(self, name: str) -> None:
        row = self.state.get_source(name)
        if not row or not row.get("config_json") or self.state.source_removed(name):
            return
        payload = json.loads(row["config_json"])
        payload["enabled"] = bool(row.get("enabled", payload.get("enabled", True)))
        registered = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        held = next((s for s in self.config.sources if s.name == name), None)
        if held is None or held.model_dump(mode="json") != registered.model_dump(mode="json"):
            self._hold(registered)

    def config_digest(self, name: str) -> str | None:
        row = self.state.get_source(name)
        text = str((row or {}).get("config_json") or "")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text else None

    def _hold(self, source: SourceConfig) -> None:
        self.config.sources = [s for s in self.config.sources if s.name != source.name]
        self.config.sources.append(source)

    def list_sources(
        self,
        enabled: bool | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> list[dict]:
        where = [
            "NOT EXISTS (SELECT 1 FROM removed_sources "
            "WHERE removed_sources.source_id = sources.id)"
        ]
        params: list[object] = []
        if enabled is not None:
            where.append("enabled=?")
            params.append(int(enabled))
        if status:
            where.append("last_status=?")
            params.append(status)
        if source_type:
            where.append("type=?")
            params.append(source_type)
        if knowledge_base and knowledge_base == self.config.knowledge_base_alias:
            knowledge_base = self.config.knowledge_base_id
        if knowledge_base and knowledge_base != self.config.knowledge_base_id:
            where.append("knowledge_base_id=?")
            params.append(knowledge_base)
        elif knowledge_base:
            where.append(
                "NOT EXISTS (SELECT 1 FROM knowledge_base_lifecycle kl "
                "WHERE kl.kb_id = sources.knowledge_base_id)"
            )
        clause = "WHERE " + " AND ".join(where) if where else ""
        params.extend([limit, offset])
        sources = []
        rows = self.state.rows(
            f"SELECT * FROM sources {clause} ORDER BY name LIMIT ? OFFSET ?",
            tuple(params),
        )
        checkpoints = checkpoint_views(self.state, [str(row["id"]) for row in rows])
        health = health_by_source(self.state, [dict(row) for row in rows])
        for row in rows:
            source = dict(row)
            checkpoint = checkpoints.get(str(source["id"]))
            source["health"] = health.get(str(source["name"]))
            source["last_status"] = scored_status(source.get("last_status"), source["health"])
            upload_dir = owned_upload_directory(
                self.config.pheasant.state_path,
                str(source["name"]),
                str(source["type"]),
                str(source["path"]),
            )
            from pheasant.sync.zip_archive import is_archive

            if upload_dir is not None and upload_dir.is_dir():
                try:
                    source["uploaded_archives"] = sorted(
                        entry.name
                        for entry in islice(upload_dir.iterdir(), 1000)
                        if entry.is_file() and is_archive(entry.name)
                    )[:20]
                except OSError:
                    source["uploaded_archives"] = []
            try:
                configured = json.loads(source.get("config_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                configured = {}
            repo = configured.get("repo") if isinstance(configured, dict) else None
            if isinstance(repo, dict) and repo.get("clone_url"):
                evidence = dict(checkpoint.repository) if checkpoint is not None else {}
                evidence.setdefault("managed", True)
                evidence.setdefault("remote_url", repo.get("clone_url"))
                evidence.setdefault("requested_ref", repo.get("clone_ref"))
                evidence["fresh"] = bool(
                    evidence.get("fresh") and source.get("last_status") == "healthy"
                )
                source["repository"] = evidence
            source["checkpoint"] = dict(checkpoint.summary) if checkpoint is not None else None
            sources.append(source)
        if sources:
            from pheasant.registry import source_owners

            owned = source_owners.owners(self.state, [str(s["name"]) for s in sources])
            for source in sources:
                source["owner"] = owned.get(str(source["name"]))
        return sources


CHECKPOINT_LIST_LIMIT = 100


def summarized_checkpoint(checkpoint: dict[str, Any] | None) -> dict[str, Any] | None:
    if not checkpoint:
        return checkpoint
    shortened: list[str] = []
    compact = dict(checkpoint)
    for part in ("cursor", "high_watermark"):
        values = checkpoint.get(part)
        if not isinstance(values, dict):
            continue
        kept = {}
        for key, value in values.items():
            if isinstance(value, (list, dict)) and len(value) > CHECKPOINT_LIST_LIMIT:
                kept[key] = len(value)
                shortened.append(f"{part}.{key}")
            else:
                kept[key] = value
        compact[part] = kept
    if shortened:
        compact["summarized"] = shortened
    return compact
