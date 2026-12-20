from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from pheasant.config.schema import SourceConfig, SourceType
from pheasant.registry.source_registry import SourceRegistry
from pheasant.services import index_queue as index_queue_service
from pheasant.services import ingestion as ingestion_service
from pheasant.services import snapshots as snapshot_service


class ReadinessCheckRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "Which gate sets to evaluate. Empty means all four."}
    )

    gate_sets: list[str] | None = None


class SubmittedDocument(BaseModel):
    relative_path: str
    text: str
    idempotency_key: str | None = None
    metadata: dict | None = None


class SubmitDocumentsRequest(BaseModel):
    content_encoding: str = "utf-8"
    documents: list[SubmittedDocument]
    source_name: str = "submissions"
    knowledge_base: str | None = None
    submission_id: str | None = None
    agent_id: str | None = None


class SealSnapshotRequest(BaseModel):
    knowledge_base: str | None = None
    label: str | None = None
    sealed_by: str | None = None
    note: str | None = None


def register_readiness_routes(app: FastAPI, *, config: Any, services: Any, engine: Any) -> None:
    @app.get(
        "/readiness/contract",
        description=(
            "What this build supports, with a digest a harness can pin.\n"
            "\n"
            "Served whether or not `readiness.enabled` is set: a harness's first\n"
            'question is "can this region be measured", and answering it with a 404\n'
            "is indistinguishable from an old build that has no contract at all.\n"
            "The payload reports `readiness_enabled` so the caller can tell."
        ),
    )
    def readiness_contract() -> dict:
        from pheasant.readiness.contract import build_contract

        return build_contract(config)

    @app.post(
        "/readiness/check",
        description=(
            "Probe this region and return the go/no-go verdict per gate set.\n"
            "\n"
            "Gated on `readiness.enabled`, unlike the contract above, because this\n"
            "one *writes*: it submits documents to a scratch source, indexes them\n"
            "and seals snapshots. A region that has not opted in should not have a\n"
            "stranger's HTTP request start indexing."
        ),
    )
    def readiness_check(req: ReadinessCheckRequest) -> dict:
        if not config.readiness.enabled:
            raise HTTPException(
                status_code=409,
                detail=(
                    "readiness.enabled is off. A check submits documents, indexes them "
                    "and seals snapshots, so it is opt-in."
                ),
            )
        from pheasant.readiness.gates import GATE_SETS
        from pheasant.readiness.runner import run_readiness_check

        return run_readiness_check(
            services,
            sync=_readiness_sync,
            gate_sets=tuple(req.gate_sets or GATE_SETS),
        )

    def _readiness_sync(source_name: str) -> dict:
        from pheasant.readiness.probes import PROBE_SOURCE

        if source_name != PROBE_SOURCE:
            raise ValueError(f"the readiness plane only indexes {PROBE_SOURCE}")
        directory = Path(services.landing_zone().directory(source_name))
        if not any(source.name == source_name for source in config.sources):
            source = SourceConfig(
                name=source_name,
                type=SourceType.document_folder,
                path=directory,
                description="Readiness probe scratch source. Safe to delete.",
                enabled=True,
            )
            SourceRegistry(config, services.state).register_source(source)
            config.sources.append(source)
        return engine.sync_source(source_name, mode="incremental")

    @app.post(
        "/ingest/submit",
        description="Persist documents with an idempotency key and a receipt per item.",
    )
    def ingest_submit(req: SubmitDocumentsRequest) -> dict:
        items = [
            ingestion_service.SubmissionItem(
                relative_path=entry.relative_path,
                content=ingestion_service.decode_submission_content(
                    entry.text, req.content_encoding
                ),
                idempotency_key=entry.idempotency_key,
                metadata=entry.metadata or {},
            )
            for entry in req.documents
        ]
        return ingestion_service.submit(
            services,
            ingestion_service.SubmissionRequest(
                items=items,
                source_name=req.source_name,
                knowledge_base=req.knowledge_base,
                submission_id=req.submission_id,
                agent_id=req.agent_id,
            ),
        )

    @app.get(
        "/ingest/status",
        description="Receipts: accepted, indexed, rejected or failed, per submitted item.",
    )
    def ingest_status(
        knowledge_base: str | None = None,
        idempotency_key: str | None = None,
        submission_id: str | None = None,
    ) -> dict:
        return ingestion_service.ingest_status(
            services,
            knowledge_base,
            idempotency_key=idempotency_key,
            submission_id=submission_id,
        )

    @app.get(
        "/queue",
        description=(
            "Outstanding index tasks, each with its pre-claim state.\n"
            "\n"
            "What a ``status: queued`` sync is doing between being published and\n"
            "being claimed by an indexer, which no other route can see."
        ),
    )
    def index_queue(knowledge_base: str | None = None, limit: int = 50) -> dict:
        return index_queue_service.queue_status(services, knowledge_base, limit=limit)

    @app.get(
        "/indexing/timings",
        description="Time from change detection to sync end: p50/p95/p99 per stage.",
    )
    def indexing_timings(
        knowledge_base: str | None = None,
        hours: float = 24.0,
        source: str | None = None,
        recent: int = 20,
    ) -> dict:
        from pheasant.services import indexing_timings as timings_service

        return timings_service.indexing_timings(
            services, knowledge_base, hours=hours, source=source, recent=recent
        )

    @app.post(
        "/ingest/acknowledge",
        description="Cross the index barrier for receipts whose artifacts now exist.",
    )
    def ingest_acknowledge(
        knowledge_base: str | None = None, submission_id: str | None = None
    ) -> dict:
        return ingestion_service.acknowledge_indexed(services, knowledge_base, submission_id)

    @app.get(
        "/ingest/reconcile", description="Submitted against held, with the silent-loss count named."
    )
    def ingest_reconcile(
        knowledge_base: str | None = None, submission_id: str | None = None
    ) -> dict:
        return ingestion_service.reconcile(services, knowledge_base, submission_id)

    @app.post(
        "/snapshots/seal", description="Seal the current state as a run's reference snapshot."
    )
    def snapshot_seal(req: SealSnapshotRequest) -> dict:
        return snapshot_service.seal(
            services,
            snapshot_service.SealRequest(
                knowledge_base=req.knowledge_base,
                label=req.label,
                sealed_by=req.sealed_by,
                note=req.note,
            ),
        )

    @app.get("/snapshots", description="Every snapshot this region holds, saying which are sealed.")
    def snapshot_list(knowledge_base: str | None = None, limit: int = 50) -> dict:
        return snapshot_service.catalogue(services, knowledge_base, limit=limit)

    @app.get(
        "/snapshots/{snapshot_id}",
        description="One snapshot's manifest, and whether the region still stands there.",
    )
    def snapshot_get(snapshot_id: str) -> dict:
        payload = snapshot_service.describe(services, snapshot_id)
        payload["verification"] = snapshot_service.verify(services, snapshot_id)
        return payload
