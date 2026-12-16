"""Apply durable artifact file intents on the writing tier only."""

from __future__ import annotations

import base64
import json
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from pheasant.config.schema import PheasantConfig
from pheasant.ingestion.landing_service import LocalLandingZone
from pheasant.persistence import artifact_outbox, commit_fence
from pheasant.registry.kb_names import qualify
from pheasant.registry.source_registry import SourceRegistry
from pheasant.sync import archived

#: Outbox operations ``services.artifact_records`` hands over for a record a
#: serving replica cannot write (spelled here too: sync cannot import services).
RECORD_WRITE = "record"
RECORD_ARCHIVE = "record_archive"
#: The configured knowledge base's artifacts source (``services.artifact_scope``);
#: a pooled knowledge base's is ``<kb>~artifacts``.
ARTIFACTS = "artifacts"
EARLY_TASKS: ContextVar[tuple[dict, ...]] = ContextVar("artifact_early_tasks", default=())


def source_of(engine: Any, task: dict) -> str:
    """The artifacts source a task's knowledge base owns."""

    configured = engine.config.knowledge_base_id
    return qualify(str(task.get("kb_id") or configured), ARTIFACTS, configured)


def _apply_record(engine: Any, task: dict) -> str | None:
    """Write or archive one record file; the record source to sync, if any."""

    from pheasant.artifacts.store import write_record_file

    payload = json.loads(task["payload_json"])
    source = engine._source(payload["source"])
    root = Path(source.path).resolve()
    path = (root / payload["path"]).resolve()
    path.relative_to(root)  # a payload never names a file outside its source
    with engine._source_write_lock(source.name), engine.state.conn:
        suffix = " FOR UPDATE"
        current = engine.state.rows(
            "SELECT revision FROM artifact_outbox WHERE kb_id=? AND folder=?" + suffix,
            (task["kb_id"], task["folder"]),
        )
        if not current or current[0]["revision"] != task["revision"]:
            return None
        if task["operation"] == RECORD_WRITE:
            if not path.exists():  # append-only: a record file is never rewritten
                write_record_file(path, payload["content"])
            return source.name
        if path.exists():
            os.replace(path, path.parent / (path.name + ".archived"))
        return None


def apply(engine: Any) -> tuple[int, list[str], list[dict], list[str]]:
    """Apply pending intents: ``(completed, artifacts sources to index, tasks, record sources)``.

    Every knowledge base's: each lands in its own artifacts source.
    """

    tasks = artifact_outbox.pending_in_region(engine.state, engine.config.knowledge_base_id)
    if not tasks:
        return 0, [], [], []
    zone = LocalLandingZone(engine.paths.state)
    to_index: list[str] = []
    completed = 0
    acknowledgments: list[dict] = []
    record_sources: list[str] = []
    for task in tasks:
        kb, name = task["kb_id"], source_of(engine, task)
        try:
            if task["operation"] in (RECORD_WRITE, RECORD_ARCHIVE):
                synced = _apply_record(engine, task)
                if synced and synced not in record_sources:
                    record_sources.append(synced)
                acknowledgments.append({**task, "_sync_source": synced})
                completed += 1
                continue
            synced = None
            with engine._source_write_lock(name), engine.state.conn:
                suffix = " FOR UPDATE"
                current = engine.state.rows(
                    "SELECT revision FROM artifact_outbox WHERE kb_id=? AND folder=?" + suffix,
                    (kb, task["folder"]),
                )
                if not current or current[0]["revision"] != task["revision"]:
                    continue
                payload = json.loads(task["payload_json"])
                if not engine.state.get_source(name):
                    _register(engine, name, zone.directory(name), payload)
                if task["operation"] == "publish":
                    live = engine.state.rows(
                        "SELECT archived_at FROM saved_artifacts WHERE kb_id=? AND id=?",
                        (kb, payload["artifact_id"]),
                    )
                    if live and not live[0]["archived_at"]:
                        files = [(n, text.encode("utf-8")) for n, text in payload["files"]]
                        files.extend(
                            (n, base64.b64decode(data, validate=True))
                            for n, data in payload.get("binary_files", [])
                        )
                        for file_name, content in files:
                            zone.write(
                                name,
                                f"{task['folder']}/{file_name}",
                                content,
                                unique=False,
                            )
                        if payload.get("index", True):
                            synced = name
                            if name not in to_index:
                                to_index.append(name)
            # The operation owns the same source lock; apply obtains it itself.
            if task["operation"] == "remove":
                archived.apply(engine, name)
            acknowledgments.append({**task, "_sync_source": synced})
            completed += 1
        except Exception as exc:
            engine.state.execute(
                "UPDATE artifact_outbox SET last_error=? WHERE kb_id=? AND folder=? AND revision=?",
                (str(exc)[:1000], kb, task["folder"], task["revision"]),
            )
            raise
    return completed, to_index, acknowledgments, record_sources


def _register(engine: Any, name: str, directory: Any, payload: dict) -> None:
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": name,
                    "type": "document_folder",
                    "path": directory,
                    "include": ["**/*"],
                    "sync": payload.get("pacing", {"on_startup": False}),
                }
            ]
        }
    ).sources[0]
    SourceRegistry(engine.config, engine.state).register_source(source)


def acknowledge(engine: Any, tasks: list[dict]) -> None:
    state = engine.state
    version = commit_fence.lance_version(getattr(engine, "vectors", None))
    for task in tasks:
        removing = task["operation"] == "remove"
        with state.conn:
            deleted = state.conn.execute(
                "DELETE FROM artifact_outbox WHERE kb_id=? AND folder=? AND revision=?",
                (task["kb_id"], task["folder"], task["revision"]),
            )
            if deleted.rowcount and task["operation"] in ("publish", "remove"):
                outcome = "projected"
                if removing:
                    # Confirm suppression of every file, including attachments.
                    paths = [
                        f"{task['folder']}/{n}" for n in json.loads(task["payload_json"])["names"]
                    ]
                    remaining = state.rows(
                        "SELECT 1 FROM artifacts WHERE source_id=?"
                        " AND relative_path=ANY(?) LIMIT 1",
                        (source_of(engine, task), paths),
                    )
                    if remaining:
                        raise RuntimeError("Artifact removal has not finished")
                    outcome = "removed"
                elif json.loads(task["payload_json"]).get("index", True):
                    # A degraded pass may omit just this page. Freeze the failure
                    # before acknowledging, even if a later pass repairs it.
                    page = json.loads(task["payload_json"])["files"][0][0]
                    if not state.rows(
                        "SELECT 1 FROM artifacts a JOIN artifact_receipts r ON r.digest=a.sha256"
                        " WHERE r.kb_id=? AND r.revision=? AND a.source_id=? AND a.relative_path=?"
                        " AND EXISTS(SELECT 1 FROM chunks c WHERE c.artifact_id=a.id)",
                        (
                            task["kb_id"],
                            task["revision"],
                            source_of(engine, task),
                            f"{task['folder']}/{page}",
                        ),
                    ):
                        outcome = "failed"
                state.conn.execute(
                    "UPDATE artifact_receipts SET outcome=?,lance_version=?"
                    " WHERE kb_id=? AND revision=? AND outcome='received'",
                    (outcome, version, task["kb_id"], task["revision"]),
                )


def publish_item(engine: Any, source: str, path: str, digest: str, manifest: dict) -> None:
    """Prove this report alone, without advancing the source watermark."""
    matches = []
    for task in EARLY_TASKS.get():
        if task.get("operation") != "publish" or task.get("_sync_source") != source:
            continue
        payload = json.loads(task["payload_json"])
        if (
            payload.get("index", True)
            and payload.get("files")
            and (f"{task['folder']}/{payload['files'][0][0]}" == path)
        ):
            matches.append(task)
    if not matches:
        return
    if engine.vectors is not None:
        engine.vectors.flush()
    from pheasant.sync import graph_flush

    graph_flush.flush_source(engine, source)
    with engine._sync_mutex:
        engine.checkpoint_graph(source, manifest)
    version = commit_fence.lance_version(engine.vectors)
    with engine.state.conn:
        commit_fence.check(engine.state)
        for task in matches:
            engine.state.conn.execute(
                "UPDATE artifact_receipts SET outcome='projected',lance_version=?"
                " WHERE kb_id=? AND revision=? AND digest=? AND outcome='received'"
                " AND EXISTS(SELECT 1 FROM artifact_outbox o WHERE o.kb_id=?"
                " AND o.folder=? AND o.revision=?)"
                " AND EXISTS(SELECT 1 FROM artifacts a WHERE a.source_id=?"
                " AND a.relative_path=? AND a.sha256=? AND EXISTS"
                " (SELECT 1 FROM chunks c WHERE c.artifact_id=a.id))",
                (
                    version,
                    task["kb_id"],
                    task["revision"],
                    digest,
                    task["kb_id"],
                    task["folder"],
                    task["revision"],
                    source,
                    path,
                    digest,
                ),
            )
