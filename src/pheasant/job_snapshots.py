from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STALL_AFTER_SECONDS = 300.0

SNAPSHOT_HEARTBEAT_SECONDS = 30.0
SNAPSHOT_STALE_SECONDS = 150.0


class JobSnapshotStore:
    def __init__(self, path: str | Path, max_records: int) -> None:
        self.path = Path(path)
        self.max_records = max(1, int(max_records))

    def write(self, payload: dict[str, Any]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        job_id = str(payload.get("id") or "")
        if not job_id:
            return
        temporary = self.path / (
            f".{job_id}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
        )
        target = self.path / f"{job_id}.json"
        try:
            temporary.write_text(
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                encoding="utf-8",
            )
            os.replace(temporary, target)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        self._evict()

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self._read(self.path / f"{job_id}.json")

    def list(self) -> list[dict[str, Any]]:
        if not self.path.is_dir():
            return []
        records: list[dict[str, Any]] = []
        for path in self.path.glob("*.json"):
            record = self._read(path)
            if record is not None:
                records.append(record)
        return records

    def reap_stale(self, keep: set[str]) -> None:
        for path in list(self.path.glob("*.json")) if self.path.is_dir() else []:
            if path.stem in keep:
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            record = self._read(path)
            if isinstance(raw, dict) and raw.get("active") and record and not record["active"]:
                try:
                    self.write(record)
                except OSError:
                    return

    def clear_finished(self, job_id: str | None = None) -> set[str]:
        removed: set[str] = set()
        candidates = [self.path / f"{job_id}.json"] if job_id else list(self.path.glob("*.json"))
        for path in candidates:
            record = self._read(path)
            if record is None or bool(record.get("active")):
                continue
            try:
                path.unlink()
            except OSError:
                continue
            removed.add(str(record.get("id") or path.stem))
        return removed

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            written = path.stat().st_mtime
        except (OSError, json.JSONDecodeError, TypeError):
            return None
        if not isinstance(payload, dict) or not payload.get("id"):
            return None
        silent = time.time() - written
        if payload.get("active") and silent > SNAPSHOT_STALE_SECONDS:
            return _interrupted(payload, written, silent)
        return _refresh_snapshot(payload)

    def _evict(self) -> None:
        if sum(1 for _ in self.path.glob("*.json")) <= self.max_records:
            return
        records = self.list()
        if len(records) <= self.max_records:
            return
        finished = sorted(
            (record for record in records if not record.get("active")),
            key=lambda record: str(record.get("finished_at") or record.get("started_at") or ""),
        )
        for record in finished[: max(0, len(records) - self.max_records)]:
            try:
                (self.path / f"{record['id']}.json").unlink()
            except OSError:
                return


def _interrupted(payload: dict[str, Any], written: float, silent: float) -> dict[str, Any]:
    ended = datetime.fromtimestamp(written, UTC).replace(microsecond=0).isoformat()
    payload.update(
        status="failed",
        active=False,
        stalled=False,
        finished_at=ended.replace("+00:00", "Z"),
        error=f"interrupted: the process running this job stopped reporting {int(silent)}s ago "
        "(likely restarted); start the sync again",
    )
    for source in payload.get("sources") or []:
        if isinstance(source, dict) and source.get("active"):
            source.update(active=False, stalled=False, status="failed", phase="failed")
    return payload


def _refresh_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(UTC)
    stalled = False
    for source in payload.get("sources") or []:
        if not isinstance(source, dict):
            continue
        timestamp = source.get("last_progress_at")
        seconds = float(source.get("seconds_since_progress") or 0.0)
        if timestamp:
            try:
                then = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                seconds = max(0.0, (now - then).total_seconds())
            except ValueError:
                pass
        source["seconds_since_progress"] = seconds
        source["stalled"] = bool(source.get("active")) and seconds > STALL_AFTER_SECONDS
        stalled = stalled or bool(source["stalled"])
    payload["stalled"] = stalled
    return payload


FAILED_SYNC_STATUSES = frozenset({"failed", "timeout", "limit_exceeded"})


def sync_job_status(statuses: list[str]) -> str:
    if any(status in FAILED_SYNC_STATUSES for status in statuses):
        return "failed"
    if any(status == "cancelled" for status in statuses):
        return "cancelled"
    return "succeeded"
