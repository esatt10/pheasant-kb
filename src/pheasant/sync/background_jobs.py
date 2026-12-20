from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from pheasant.job_snapshots import FAILED_SYNC_STATUSES, sync_job_status

logger = logging.getLogger(__name__)

ProgressEvent = dict[str, Any]


def forward_progress(
    jobs: Any, job_id: str, source: str | None = None
) -> Callable[[ProgressEvent], None]:
    def forward(event: ProgressEvent) -> None:
        meta = event.get("meta") or {}
        jobs.progress(
            job_id,
            phase=event.get("phase"),
            current=event.get("current"),
            total=event.get("total"),
            detail=event.get("detail"),
            source=meta.get("source") or source,
            stats=meta,
        )

    return forward


def finish_sync_job(jobs: Any, job_id: str, results: Sequence[Any]) -> None:
    failed = [r for r in results if r.status in FAILED_SYNC_STATUSES]
    jobs.finish(
        job_id,
        sync_job_status([r.status for r in results]),
        error=(failed[0].details.get("error") or failed[0].status) if failed else None,
        result={
            "results": [
                {
                    "source_id": r.source_id,
                    "indexed_artifacts": r.indexed_artifacts,
                    "skipped_artifacts": r.skipped_artifacts,
                    "status": r.status,
                }
                for r in results
            ]
        },
    )


def run_sync_job(
    jobs: Any,
    label: str,
    targets: Sequence[str],
    run: Callable[[Callable[[ProgressEvent], None] | None], Sequence[Any]],
) -> list[Any]:
    if jobs is None or not targets:
        return list(run(None))
    job = jobs.create("sync", label, list(targets))
    try:
        results = list(run(forward_progress(jobs, job.id)))
    except Exception as exc:
        jobs.finish(job.id, "failed", error=str(exc))
        raise
    finish_sync_job(jobs, job.id, results)
    return results
