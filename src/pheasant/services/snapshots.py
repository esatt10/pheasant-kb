from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.evaluation.snapshots import build_snapshot
from pheasant.evaluation.store import list_snapshots, load_snapshot, save_snapshot
from pheasant.services import ServiceContext
from pheasant.services.errors import SnapshotDrifted, SnapshotNotFound

PINNED_SECTIONS = ("corpus", "graph", "retrieval", "memory", "security")


def _now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class SealRequest:
    knowledge_base: str | None = None
    label: str | None = None
    sealed_by: str | None = None
    note: str | None = None
    effective_as_of: str | None = None


def seal(context: ServiceContext, request: SealRequest) -> dict[str, Any]:
    kb_id = context.knowledge_base(request.knowledge_base)
    manifest = build_snapshot(
        context.state,
        context.config,
        graph=context.graph,
        effective_as_of=request.effective_as_of,
    )
    save_snapshot(context.state, manifest)
    now = _now()
    context.state.execute(
        """INSERT INTO snapshot_seals(
            snapshot_id,kb_id,label,sealed_at,sealed_by,corpus_digest,manifest_digest,note
        )
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT (snapshot_id) DO NOTHING""",
        (
            manifest.snapshot_id,
            kb_id,
            request.label,
            now,
            request.sealed_by,
            _section_digest(manifest, "corpus"),
            _manifest_digest(manifest),
            request.note,
        ),
    )
    return describe(context, manifest.snapshot_id)


def describe(context: ServiceContext, snapshot_id: str) -> dict[str, Any]:
    manifest = load_snapshot(context.state, snapshot_id)
    if manifest is None:
        raise SnapshotNotFound(snapshot_id)
    rows = context.state.rows("SELECT * FROM snapshot_seals WHERE snapshot_id=?", (snapshot_id,))
    seal_row = dict(rows[0]) if rows else {}
    return {
        "snapshot_id": snapshot_id,
        "kb_id": manifest.kb_id,
        "created_at": manifest.created_at,
        "effective_as_of": manifest.effective_as_of,
        "complete": manifest.complete,
        "incomplete": list(manifest.incomplete),
        "sealed": bool(seal_row),
        "sealed_at": seal_row.get("sealed_at"),
        "sealed_by": seal_row.get("sealed_by"),
        "label": seal_row.get("label"),
        "note": seal_row.get("note"),
        "manifest": manifest.as_dict(),
    }


def catalogue(
    context: ServiceContext, knowledge_base: str | None = None, *, limit: int = 50
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    sealed = {
        str(row["snapshot_id"]): dict(row)
        for row in context.state.rows(
            "SELECT * FROM snapshot_seals WHERE kb_id=? ORDER BY sealed_at DESC LIMIT ?",
            (kb_id, int(limit)),
        )
    }
    manifests = list_snapshots(context.state, kb_id, limit=limit)
    return {
        "knowledge_base": kb_id,
        "snapshots": [
            {
                "snapshot_id": manifest.snapshot_id,
                "created_at": manifest.created_at,
                "effective_as_of": manifest.effective_as_of,
                "complete": manifest.complete,
                "sealed": manifest.snapshot_id in sealed,
                "sealed_at": sealed.get(manifest.snapshot_id, {}).get("sealed_at"),
                "label": sealed.get(manifest.snapshot_id, {}).get("label"),
            }
            for manifest in manifests
        ],
    }


def verify(context: ServiceContext, snapshot_id: str) -> dict[str, Any]:
    manifest = load_snapshot(context.state, snapshot_id)
    if manifest is None:
        raise SnapshotNotFound(snapshot_id)
    live = build_snapshot(context.state, context.config, graph=context.graph)
    drifted = [
        name for name in manifest.differences(live) if name.split(".", 1)[0] in PINNED_SECTIONS
    ]
    return {
        "snapshot_id": snapshot_id,
        "current": not drifted,
        "live_snapshot_id": live.snapshot_id,
        "drifted": drifted,
        "drifted_sections": sorted({name.split(".", 1)[0] for name in drifted}),
    }


def require_current(context: ServiceContext, snapshot_id: str) -> dict[str, Any]:
    report = verify(context, snapshot_id)
    if not report["current"]:
        raise SnapshotDrifted(snapshot_id, report["drifted"])
    return report


def _section_digest(manifest: Any, section: str) -> str:
    values = manifest.sections().get(section) or {}
    return json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)[:64]


def _manifest_digest(manifest: Any) -> str:
    return manifest.snapshot_id
