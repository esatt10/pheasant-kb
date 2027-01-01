from __future__ import annotations

import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any

from pheasant.packs import EXTENSION, container, keys, layers, versions
from pheasant.packs.connector import opened_folder, stored_file
from pheasant.packs.faults import PackFault
from pheasant.persistence import answer_checks, document_history
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit, kb_scope, pack_follow, packs
from pheasant.services.errors import DocumentNotFound, InvalidRequest
from pheasant.services.pack_errors import from_fault

logger = logging.getLogger(__name__)


def forget_text(context: ServiceContext, source: str, paths: list[str]) -> None:
    from pheasant.services import answer_reuse

    state = context.state
    document_history.purge_paths(state, source, paths)
    like = f"%|{source}|%"
    state.execute("DELETE FROM answer_reuse WHERE sources LIKE ?", (like,))
    state.execute("DELETE FROM source_guides WHERE source_name=?", (source,))
    clause, params = state.dialect.in_clause("a_path", paths)
    other, extra = state.dialect.in_clause("b_path", paths)
    state.execute(
        f"DELETE FROM evidence_stances WHERE (a_source=? AND {clause}) OR (b_source=? AND {other})",
        (source, *params, source, *extra),
    )
    for row in state.rows("SELECT answer_id, answer_json FROM answer_streams"):
        if _cites(row["answer_json"], source, paths):
            state.execute("DELETE FROM answer_streams WHERE answer_id=?", (row["answer_id"],))
    answer_checks.forget(state)
    forget = getattr(answer_reuse, "forget_cached", None)
    if callable(forget):
        forget()


def _cites(raw: Any, source: str, paths: list[str]) -> bool:
    try:
        held = json.loads(raw or "{}")
        cited = held.get("citations") or (held.get("answer") or {}).get("citations") or []
        return any(
            str(c.get("source") or c.get("source_name")) == source
            and str(c.get("path") or c.get("relative_path")) in paths
            for c in cited
            if isinstance(c, dict)
        )
    except (AttributeError, TypeError, ValueError):
        return False


def _blank_saved(context: ServiceContext, kb_id: str, source: str, paths: list[str]) -> int:
    changed = 0
    for row in context.state.rows(
        "SELECT id, kind, payload_json FROM saved_artifacts WHERE kb_id=?", (kb_id,)
    ):
        payload = json.loads(row["payload_json"] or "{}")
        touched = False
        for citation in payload.get("citations") or []:
            if str(citation.get("source")) == source and str(citation.get("path")) in paths:
                for name in ("text", "snippet", "quote", "preview", "snapshot"):
                    if citation.get(name):
                        citation[name] = ""
                touched = True
        if touched:
            changed += 1
            context.state.execute(
                "UPDATE saved_artifacts SET payload_json=? WHERE id=?",
                (json.dumps(payload), row["id"]),
            )
            _flag(context, kb_id, str(row["kind"]), str(row["id"]), paths[0])
    return changed


def _flag(context: ServiceContext, kb_id: str, kind: str, item: str, path: str) -> None:
    context.state.execute(
        "INSERT INTO pack_flags(kb_id, kind, item, reason, path, version, created_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(kb_id, kind, item) DO UPDATE SET "
        "reason=excluded.reason, path=excluded.path, created_at=excluded.created_at",
        (kb_id, kind, item, "source removed", path, 0, packs.now()),
    )


def redact(
    context: ServiceContext, kb_id: str, source: str, paths: list[str], reason: str = ""
) -> dict[str, Any]:
    require_permission("sources.manage")
    if not paths:
        raise InvalidRequest("name the documents to withdraw")
    held = context.state.get_source(source)
    if not held:
        raise InvalidRequest(f"no source {source!r}")
    kb_scope.require_source(context, kb_id, source)
    from pheasant.services import portability
    from pheasant.services.archive import ArchiveRequest, archive_documents

    portability._require_owner(context, source)
    clause, params = context.state.dialect.in_clause("relative_path", paths)
    rows = context.state.rows(
        f"SELECT id, relative_path, sha256 FROM artifacts WHERE source_id=? AND {clause}",
        (source, *params),
    )
    present = {str(row["relative_path"]) for row in rows}
    if present:
        archive_documents(
            context,
            ArchiveRequest(
                documents=[str(row["id"]) for row in rows], source_name=source, knowledge_base=kb_id
            ),
        )
    done = propagate(context, source, paths)
    if not present and not done["knowledge_bases"]:
        raise DocumentNotFound(f"{source}/{paths[0]}")
    audit.record(
        context.state,
        "pack.redacted",
        "source",
        source,
        knowledge_base=kb_id,
        details={"documents": len(paths), "reason": reason[:200] or None},
    )
    return {
        "source": source,
        "documents": paths,
        "same_text": _same_text(context, source, [str(row["sha256"]) for row in rows]),
        **done,
        "next": {
            "action": "nothing: subscribers remove it from every version when they next connect",
            "who": "nobody",
        },
    }


def _same_text(context: ServiceContext, source: str, hashes: list[str]) -> list[dict[str, str]]:
    if not hashes:
        return []
    clause, params = context.state.dialect.in_clause("sha256", hashes)
    return [
        {"source": str(row["source_id"]), "path": str(row["relative_path"])}
        for row in context.state.rows(
            f"SELECT source_id, relative_path FROM artifacts WHERE source_id<>? AND {clause} "
            "ORDER BY source_id, relative_path LIMIT 50",
            (source, *params),
        )
        if portability_visible(context, str(row["source_id"]))
    ]


def portability_visible(context: ServiceContext, source: str) -> bool:
    kb = kb_scope.owner_of(source, context.config.knowledge_base_id)
    row = kb_scope.lifecycle_row(context.state, kb)
    return row is None or kb_scope.visible(row, context.state, context.config)


def propagate(context: ServiceContext, source: str, paths: list[str]) -> dict[str, Any]:
    from pheasant.services import pack_publish

    forget_text(context, source, paths)
    touched, removed = [], 0
    for row in context.state.rows("SELECT * FROM pack_series"):
        entry = json.loads(row["sections_json"] or "{}").get(source)
        if entry is None:
            continue
        series = str(row["series"])
        for path in paths:
            context.state.execute(
                "INSERT INTO pack_redactions(series, document, through, created_at) "
                "VALUES(?,?,?,?) ON CONFLICT(series, document) DO UPDATE SET "
                "through=excluded.through, created_at=excluded.created_at",
                (
                    series,
                    versions.document_key(series, str(entry["key"]), path),
                    int(row["version"]),
                    packs.now(),
                ),
            )
        work = packs.root(context) / f".work-{uuid.uuid4().hex}"
        try:
            work.mkdir(parents=True)
            _republish(context, dict(row), work)
        except PackFault as fault:
            raise from_fault(fault) from fault
        finally:
            shutil.rmtree(work, ignore_errors=True)
        removed += _drop_releases(context, series, int(row["version"]))
        pack_publish.write_channel(context, series)
        touched.append(str(row["kb_id"]))
    removed += _drop_exports(context, source)
    return {"knowledge_bases": touched, "files_deleted": removed}


def _republish(context: ServiceContext, row: dict[str, Any], work: Path) -> None:
    from pheasant.services import pack_publish

    settings = json.loads(row["settings_json"])
    request = pack_publish.with_settings(context, str(row["kb_id"]), {})
    made = pack_publish.Release(context, request, row, work)
    target = work / "target"
    shutil.copytree(made.base, target)
    (target / versions.LOCAL).unlink(missing_ok=True)
    listed = {str(held["document"]) for held in pack_publish.redactions(context, made.series)}
    if not versions.redact(target, made.base_manifest, made.series, listed):
        return
    (target / versions.LOCAL).unlink()
    pair = keys.region_key(context.config, context.state, keys.SIGNING)
    manifest = dict(made.base_manifest)
    contents = versions.content(target)
    digests = versions.section_digests(contents)
    counts: dict[str, int] = {}
    for key, _path in contents:
        counts[key] = counts.get(key, 0) + 1
    manifest["sources"] = [
        {
            **{k: v for k, v in entry.items() if k != "content"},
            "documents": counts.get(str(entry["key"]), 0),
            **({"content": digests[entry["key"]]} if entry["key"] in digests else {}),
        }
        for entry in manifest.get("sources") or []
    ]
    passages = characters = 0
    reader = layers.LayerReader(target)
    try:
        for _document, chunks in reader.every():
            passages += len(chunks)
            characters += sum(len(chunk["text"]) for chunk in chunks)
    finally:
        reader.close()
    spaces = versions.spaces_of(target, manifest)
    manifest["spaces"] = [
        {
            **space,
            "passages": (target / f"vectors-{space['layer']}.sha").stat().st_size
            // layers.HASH_BYTES,
        }
        for space in spaces
    ]
    paths = [target / container.DOCUMENTS, target / container.CHUNKS]
    for space in spaces:
        paths += [target / f"vectors-{space['layer']}.{end}" for end in ("f32", "sha")]
    manifest.update(
        created=packs.now(),
        counts={"documents": len(contents), "passages": passages, "characters": characters},
        layers=[container.layer_entry(path) for path in paths],
        **made.fields(),
    )
    publisher = str(manifest.get("publisher") or "")
    recipients = pack_publish._own(
        [keys.parse_recipient(r) for r in settings.get("recipients") or []], context
    )
    digest, final = packs.seal(
        context, target, container.canonical(manifest), pair, publisher, paths, recipients
    )
    size = final.stat().st_size
    context.state.execute(
        "INSERT INTO pack_versions(digest, kb_id, name, file, size_bytes, signer, encrypted, "
        "documents, passages, report_json, created_by, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(digest) DO NOTHING",
        (
            digest,
            row["kb_id"],
            str(manifest.get("name") or row["kb_id"]),
            final.name,
            size,
            pair.fingerprint,
            int(bool(recipients)),
            len(contents),
            passages,
            json.dumps({"redaction": True, "parts": []}),
            row["created_by"],
            packs.now(),
        ),
    )
    pack_publish._finish(
        context, made, str(row["kb_id"]), target, {"digest": digest, "bytes": size}, pair, settings
    )


def _drop_releases(context: ServiceContext, series: str, through: int) -> int:
    gone = 0
    for row in context.state.rows(
        "SELECT digest, delta_digest FROM pack_releases WHERE series=? AND version<=?",
        (series, through),
    ):
        for digest in (row["digest"], row["delta_digest"]):
            path = packs.root(context) / f"{digest}{EXTENSION}"
            if digest and path.is_file():
                path.unlink()
                gone += 1
    context.state.execute(
        "UPDATE pack_releases SET delta_digest=NULL, delta_bytes=NULL "
        "WHERE series=? AND version<=?",
        (series, through),
    )
    return gone


def _drop_exports(context: ServiceContext, source: str) -> int:
    gone = 0
    published = {
        str(row["digest"]) for row in context.state.rows("SELECT digest FROM pack_releases")
    }
    for row in context.state.rows("SELECT digest, file, report_json FROM pack_versions"):
        if str(row["digest"]) in published:
            continue
        parts = json.loads(row["report_json"] or "{}").get("parts") or []
        path = packs.root(context) / str(row["file"])
        if any(p.get("source") == source for p in parts) and path.is_file():
            path.unlink()
            gone += 1
    return gone


def receive(context: ServiceContext, kb_id: str, listed: list[dict[str, Any]]) -> int:
    row, detail = pack_follow.held(context, kb_id)
    known = {str(r["document"]): int(r["through"]) for r in detail.get("redacted") or []}
    fresh = [
        {"document": str(r["document"]), "through": int(r["through"])}
        for r in listed
        if known.get(str(r.get("document")), -1) < int(r.get("through") or 0)
    ]
    if not fresh:
        return 0
    series = str(detail["series"])
    merged = {**known, **{r["document"]: r["through"] for r in fresh}}
    places: dict[str, set[str]] = {}
    current_hit = False
    for held in context.state.rows("SELECT * FROM pack_held WHERE kb_id=?", (kb_id,)):
        file = stored_file(str(row["workspace_id"]), str(held["digest"]))
        folder = opened_folder(context.config, file)
        if not folder.is_dir():
            continue
        manifest = container.parse_manifest((folder / container.MANIFEST).read_bytes())
        wanted = versions.withdrawn(
            manifest, [{"document": d, "through": t} for d, t in merged.items()]
        )
        for key, path in versions.redact(folder, manifest, series, wanted):
            places.setdefault(key, set()).add(path)
            current_hit = current_hit or held["digest"] == row["digest"]
    _drop_received(context, series)
    purge: dict[str, list[str]] = {
        name: list(paths) for name, paths in (detail.get("purge") or {}).items()
    }
    for name in detail.get("sources") or []:
        source = context.state.get_source(name) or {}
        config = json.loads(source.get("config_json") or "{}")
        paths = sorted(places.get(str((config.get("pack") or {}).get("key")), set()))
        if not paths:
            continue
        purge[name] = sorted({*purge.get(name, []), *paths})
        forget_text(context, name, paths)
        _blank_saved(context, kb_id, name, paths)
    count = sum(len(paths) for paths in places.values())
    pack_follow.save(
        context,
        kb_id,
        redacted=[{"document": d, "through": t} for d, t in sorted(merged.items())],
        purge=purge or None,
        redaction={"at": packs.now(), "documents": count} if count else detail.get("redaction"),
    )
    if count:
        audit.record(
            context.state,
            "pack.redaction_applied",
            "knowledge_base",
            kb_id,
            knowledge_base=kb_id,
            details={"documents": count},
        )
    for name, paths in purge.items():
        context.indexing.start_sync(name)
        propagate(context, name, paths)
    return count


def _drop_received(context: ServiceContext, series: str) -> None:
    from pheasant.services import pack_open

    folder = packs.root(context) / pack_open.INBOX
    for path in folder.glob(f"*{EXTENSION}") if folder.is_dir() else []:
        try:
            with path.open("rb") as handle:
                sealed = container.read_head(handle)[0] if not _sealed(handle) else None
        except PackFault:
            continue
        if sealed is None or str((sealed.get("series") or {}).get("id")) == series:
            path.unlink(missing_ok=True)


def _sealed(handle: Any) -> bool:
    from pheasant.packs import envelope

    return envelope.is_sealed(handle)


def finish(context: ServiceContext, kb_id: str) -> None:
    _row, detail = pack_follow.held(context, kb_id)
    waiting = dict(detail.get("purge") or {})
    if not waiting:
        return
    left: dict[str, list[str]] = {}
    for name, paths in waiting.items():
        clause, params = context.state.dialect.in_clause("relative_path", list(paths))
        if context.state.rows(
            f"SELECT 1 FROM artifacts WHERE source_id=? AND {clause} LIMIT 1", (name, *params)
        ):
            left[name] = list(paths)
            context.indexing.start_sync(name)
            continue
        forget_text(context, name, list(paths))
    pack_follow.save(context, kb_id, purge=left or None)
