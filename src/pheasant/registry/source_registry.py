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
from pheasant.sync.health import scored_status, source_health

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
                    # A configured upload source exists before its first file.
                    # On a fresh state volume its owned directory must exist
                    # before startup sync or it is reported as path_missing.
                    # Serving replicas may mount /state read-only; the writer
                    # (or db-init) creates it, so a read-only replica can defer.
                    try:
                        upload_dir.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        logger.warning(
                            "could not create configured upload directory %s",
                            upload_dir,
                            exc_info=True,
                        )
                # The UI-owned landing zone accepts every supported document.
                # A generated config may name that same source with the
                # code-shaped default include list. On restart the indexer
                # would otherwise see no ZIP/PDF and prune their indexed rows.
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
        """Register a changed source config here and keep everything indexed.

        The light sibling of ``SyncEngine.replace_source``, for a change a sync
        reconciles by itself - a page added to or taken from a web collection.
        """

        updated = PheasantConfig.model_validate({"sources": [source_payload]}).sources[0]
        self.register_source(updated)
        self._hold(updated)
        return updated

    def adopt(self, name: str) -> None:
        """Hold ``name`` as it is registered now, not as this process first read it.

        A process caches a runtime source in ``config.sources`` the first time
        it reads it, so on a fleet an indexer synced the URL list it saw first
        while an api replica had registered another. Read once per queued task.
        """

        row = self.state.get_source(name)
        if not row or not row.get("config_json") or self.state.source_removed(name):
            return
        payload = json.loads(row["config_json"])
        # Disabling writes the column, not the stored config.
        payload["enabled"] = bool(row.get("enabled", payload.get("enabled", True)))
        registered = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        held = next((s for s in self.config.sources if s.name == name), None)
        if held is None or held.model_dump(mode="json") != registered.model_dump(mode="json"):
            self._hold(registered)

    def config_digest(self, name: str) -> str | None:
        """A short digest of ``name``'s registered config, for a queued task's id.

        A sync is deduplicated by task id while one is outstanding, so a sync
        published after the source changed must not share the id of one
        already running over the old config.
        """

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
        """Registered sources, optionally only those ``knowledge_base`` owns.

        With ``knowledge_base`` the configured one lists every source no
        pooled knowledge base owns, and a pooled one lists its own.
        """

        checkpoints = {
            checkpoint["source_id"]: checkpoint
            for checkpoint in self.state.list_source_checkpoints()
        }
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
        for row in self.state.rows(
            f"SELECT * FROM sources {clause} ORDER BY name LIMIT ? OFFSET ?",
            tuple(params),
        ):
            source = dict(row)
            source["checkpoint"] = checkpoints.get(source["id"])
            # The share of the source the index can read, and the status that
            # follows from it, as of now: a dropped item no longer counts.
            source["health"] = source_health(self.state, source)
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
            # URL-backed repositories carry commit evidence in their latest
            # checkpoint. Promote it to a stable source-status field so the UI
            # and MCP clients can answer the operational question directly:
            # remote == checkout == indexed commit?
            try:
                configured = json.loads(source.get("config_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                configured = {}
            repo = configured.get("repo") if isinstance(configured, dict) else None
            if isinstance(repo, dict) and repo.get("clone_url"):
                checkpoint = source.get("checkpoint") or {}
                high_watermark = checkpoint.get("high_watermark") or {}
                evidence = dict(high_watermark.get("repository") or {})
                evidence.setdefault("managed", True)
                evidence.setdefault("remote_url", repo.get("clone_url"))
                evidence.setdefault("requested_ref", repo.get("clone_ref"))
                evidence["fresh"] = bool(
                    evidence.get("fresh") and source.get("last_status") == "healthy"
                )
                source["repository"] = evidence
            source["checkpoint"] = summarized_checkpoint(source["checkpoint"])
            sources.append(source)
        if sources:
            from pheasant.registry import source_owners

            # Who answers for each source, in one statement (Team ready).
            owned = source_owners.owners(self.state, [str(s["name"]) for s in sources])
            for source in sources:
                source["owner"] = owned.get(str(source["name"]))
        return sources


#: A checkpoint collection longer than this is listed as its length.
CHECKPOINT_LIST_LIMIT = 100


def summarized_checkpoint(checkpoint: dict[str, Any] | None) -> dict[str, Any] | None:
    """A source's checkpoint as the source listing carries it: no per-item collections.

    A web collection's checkpoint holds a validator for every page and every
    URL again: 6.9 MB of the 8.9 MB ``GET /sources`` answered for a
    17,000-page collection, which the UI polls every second while anything
    syncs. Each collection longer than :data:`CHECKPOINT_LIST_LIMIT` becomes
    its length, and ``summarized`` names what was shortened; ``GET
    /sync/status`` still carries every checkpoint whole.
    """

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
