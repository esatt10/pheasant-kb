from __future__ import annotations

from pathlib import Path
from typing import Any

from pheasant.config.schema import SourceConfig, SourceType
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.registry.source_registry import SourceRegistry


class ReadinessTools:
    config: Any
    engine: Any
    services: Any
    state: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def get_readiness_contract(self, knowledge_base: str | None = None) -> dict:
        if knowledge_base:
            self._require_knowledge_base(knowledge_base)
        from pheasant.readiness.contract import build_contract

        return build_contract(self.config)

    def run_readiness_check(
        self,
        knowledge_base: str | None = None,
        gate_sets: list[str] | None = None,
    ) -> dict:
        if knowledge_base:
            self._require_knowledge_base(knowledge_base)
        from pheasant.readiness.gates import GATE_SETS
        from pheasant.readiness.runner import run_readiness_check as _run

        return _run(
            self.services,
            sync=self._readiness_sync,
            gate_sets=tuple(gate_sets or GATE_SETS),
        )

    def _readiness_sync(self, source_name: str) -> dict:
        from pheasant.readiness.probes import PROBE_SOURCE

        if source_name != PROBE_SOURCE:
            raise ValueError(f"the readiness plane only indexes {PROBE_SOURCE}")
        directory = Path(self.services.landing_zone().directory(source_name))
        if not any(source.name == source_name for source in self.config.sources):
            source = SourceConfig(
                name=source_name,
                type=SourceType.document_folder,
                path=directory,
                description="Readiness probe scratch source. Safe to delete.",
                enabled=True,
            )
            SourceRegistry(self.config, self.state).register_source(source)
            self.config.sources.append(source)
        return self.engine.sync_source(source_name, mode="incremental")

    def submit_documents(
        self,
        knowledge_base: str,
        documents: list[dict],
        source_name: str = "submissions",
        submission_id: str | None = None,
        agent_id: str | None = None,
        content_encoding: str = "utf-8",
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import ingestion as ingestion_service

        items = [
            ingestion_service.SubmissionItem(
                relative_path=str(entry.get("relative_path") or ""),
                content=ingestion_service.decode_submission_content(
                    str(entry.get("text") or ""), content_encoding
                ),
                idempotency_key=entry.get("idempotency_key"),
                metadata=dict(entry.get("metadata") or {}),
            )
            for entry in documents or []
        ]
        return ingestion_service.submit(
            self.services,
            ingestion_service.SubmissionRequest(
                items=items,
                source_name=source_name,
                knowledge_base=knowledge_base,
                submission_id=submission_id,
                agent_id=agent_id,
            ),
        )

    def get_ingest_status(
        self,
        knowledge_base: str,
        idempotency_key: str | None = None,
        submission_id: str | None = None,
    ) -> dict:
        from pheasant.services import ingestion as ingestion_service

        return ingestion_service.ingest_status(
            self.services,
            knowledge_base,
            idempotency_key=idempotency_key,
            submission_id=submission_id,
        )

    def acknowledge_ingest(self, knowledge_base: str, submission_id: str | None = None) -> dict:
        from pheasant.services import ingestion as ingestion_service

        return ingestion_service.acknowledge_indexed(self.services, knowledge_base, submission_id)

    def get_index_queue(self, knowledge_base: str, limit: int = 50) -> dict:
        from pheasant.services import index_queue as index_queue_service

        return index_queue_service.queue_status(self.services, knowledge_base, limit=limit)

    def get_indexing_timings(
        self,
        knowledge_base: str,
        hours: float = 24.0,
        source: str | None = None,
        recent: int = 20,
    ) -> dict:
        from pheasant.services import indexing_timings as timings_service

        return timings_service.indexing_timings(
            self.services, knowledge_base, hours=hours, source=source, recent=recent
        )

    def reconcile_ingest(self, knowledge_base: str, submission_id: str | None = None) -> dict:
        from pheasant.services import ingestion as ingestion_service

        return ingestion_service.reconcile(self.services, knowledge_base, submission_id)

    def seal_snapshot(
        self,
        knowledge_base: str,
        label: str | None = None,
        sealed_by: str | None = None,
        note: str | None = None,
    ) -> dict:
        from pheasant.services import snapshots as snapshot_service

        return snapshot_service.seal(
            self.services,
            snapshot_service.SealRequest(
                knowledge_base=knowledge_base, label=label, sealed_by=sealed_by, note=note
            ),
        )

    def get_snapshot(self, knowledge_base: str, snapshot_id: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import snapshots as snapshot_service

        payload = snapshot_service.describe(self.services, snapshot_id)
        payload["verification"] = snapshot_service.verify(self.services, snapshot_id)
        return payload

    def list_snapshots(self, knowledge_base: str, limit: int = 50) -> dict:
        from pheasant.services import snapshots as snapshot_service

        return snapshot_service.catalogue(self.services, knowledge_base, limit=limit)


def register_readiness_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["get_readiness_contract"])
    @anticipated
    def get_readiness_contract(knowledge_base: str | None = None) -> dict:
        return tools.get_readiness_contract(knowledge_base)

    @mcp.tool(description=TOOLS["run_readiness_check"])
    @anticipated
    def run_readiness_check(
        knowledge_base: str | None = None,
        gate_sets: list[str] | None = None,
    ) -> dict:
        return tools.run_readiness_check(knowledge_base, gate_sets)

    @mcp.tool(description=TOOLS["submit_documents"])
    @anticipated
    def submit_documents(
        knowledge_base: str,
        documents: list[dict],
        source_name: str = "submissions",
        submission_id: str | None = None,
        agent_id: str | None = None,
        content_encoding: str = "utf-8",
    ) -> dict:
        return tools.submit_documents(
            knowledge_base, documents, source_name, submission_id, agent_id, content_encoding
        )

    @mcp.tool(description=TOOLS["get_ingest_status"])
    @anticipated
    def get_ingest_status(
        knowledge_base: str,
        idempotency_key: str | None = None,
        submission_id: str | None = None,
    ) -> dict:
        return tools.get_ingest_status(knowledge_base, idempotency_key, submission_id)

    @mcp.tool(description=TOOLS["acknowledge_ingest"])
    @anticipated
    def acknowledge_ingest(knowledge_base: str, submission_id: str | None = None) -> dict:
        return tools.acknowledge_ingest(knowledge_base, submission_id)

    @mcp.tool(description=TOOLS["get_index_queue"])
    @anticipated
    def get_index_queue(knowledge_base: str, limit: int = 50) -> dict:
        return tools.get_index_queue(knowledge_base, limit)

    @mcp.tool(description=TOOLS["get_indexing_timings"])
    @anticipated
    def get_indexing_timings(
        knowledge_base: str,
        hours: float = 24.0,
        source: str | None = None,
        recent: int = 20,
    ) -> dict:
        return tools.get_indexing_timings(knowledge_base, hours, source, recent)

    @mcp.tool(description=TOOLS["reconcile_ingest"])
    @anticipated
    def reconcile_ingest(knowledge_base: str, submission_id: str | None = None) -> dict:
        return tools.reconcile_ingest(knowledge_base, submission_id)

    @mcp.tool(description=TOOLS["seal_snapshot"])
    @anticipated
    def seal_snapshot(
        knowledge_base: str,
        label: str | None = None,
        sealed_by: str | None = None,
        note: str | None = None,
    ) -> dict:
        return tools.seal_snapshot(knowledge_base, label, sealed_by, note)

    @mcp.tool(description=TOOLS["get_snapshot"])
    @anticipated
    def get_snapshot(knowledge_base: str, snapshot_id: str) -> dict:
        return tools.get_snapshot(knowledge_base, snapshot_id)

    @mcp.tool(description=TOOLS["list_snapshots"])
    @anticipated
    def list_snapshots(knowledge_base: str, limit: int = 50) -> dict:
        return tools.list_snapshots(knowledge_base, limit)
