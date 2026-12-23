from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pheasant.packs import EXTENSION, FORMAT, container, envelope, keys, layers, probe
from pheasant.packs.documents import heading_dict, to_parsed
from pheasant.packs.faults import PackFault
from pheasant.security.identity import current_identity
from pheasant.services import (
    ServiceContext,
    audit,
    kb_scope,
    pack_approvals,
    pack_scope,
    portability,
)
from pheasant.services.errors import (
    InvalidRequest,
    NothingToShare,
    PackTooLarge,
    UnknownPack,
)
from pheasant.services.pack_errors import CompositionNeedsOwner, from_fault

logger = logging.getLogger(__name__)

KIND = "pack_export"
SUBDIR = "packs"
BATCH = 50
PREVIEW_SCAN = 300
OWN_SAMPLE = 8
ORIGIN_FIELDS = ("include", "exclude", "max_depth")
_SAVED = re.compile(r"--([0-9a-f]{16,40})/")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class ExportRequest:
    knowledge_base: str | None = None
    recipients: list[str] = field(default_factory=list)
    vectors: bool = True
    keep_access_lists: bool = False
    onward: bool = False
    licence: str | None = None
    publisher: str | None = None
    description: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def root(context: ServiceContext) -> Path:
    return Path(context.config.pheasant.exports_path) / SUBDIR


def _recipients(request: ExportRequest) -> list[tuple[str | None, bytes]]:
    try:
        return [keys.parse_recipient(text) for text in request.recipients or []]
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from None


def _scope(context: ServiceContext, request: ExportRequest) -> pack_scope.Scope:
    recipients = _recipients(request)
    return pack_scope.resolve(
        context,
        request.knowledge_base,
        audience=pack_approvals.audiences(recipients),
        sealed=bool(recipients),
        keep_access_lists=request.keep_access_lists,
        principal=request.principal,
        principal_groups=request.principal_groups,
    )


def _status(scope: pack_scope.Scope) -> str:
    return "partial" if scope.left_out or scope.unavailable else "ready"


def _report(scope: pack_scope.Scope) -> dict[str, Any]:
    per_source: dict[str, int] = defaultdict(int)
    for source, _path, _id in scope.documents:
        per_source[source] += 1
    return {
        "knowledge_base": scope.kb_id,
        "status": _status(scope),
        **({"code": "PACK_PARTIAL"} if _status(scope) == "partial" else {}),
        "documents": len(scope.documents),
        "parts": [
            {
                "source": part.source,
                "knowledge_base": part.knowledge_base,
                "type": part.type,
                "documents": per_source.get(part.source, 0),
                "included": part.allowed,
            }
            for part in scope.parts.values()
        ],
        "left_out": scope.left_out,
        "unavailable": list(scope.unavailable),
        "next": _next(scope),
    }


def _next(scope: pack_scope.Scope) -> dict[str, Any] | None:
    waiting = [
        entry
        for entry in scope.left_out
        if entry["code"] == pack_scope.NEEDS_APPROVAL and entry.get("source")
    ]
    if not waiting:
        return None
    asked = [entry for entry in waiting if entry.get("owner")]
    if asked:
        return {
            "action": "ask the owner of each part that was left out",
            "who": sorted({str(entry["owner"]) for entry in asked}),
        }
    return {
        "action": "allow these sources to travel in a pack",
        "who": "each source's owner",
        "sources": [entry["source"] for entry in waiting],
    }


def preview(context: ServiceContext, request: ExportRequest) -> dict[str, Any]:
    scope = _scope(context, request)
    held = 0
    checked = len(scope.documents) <= PREVIEW_SCAN
    if checked:
        for _document, _chunks, _ids in _documents(context, scope):
            pass
        held = sum(
            int(entry.get("documents") or 0)
            for entry in scope.left_out
            if entry["code"] == pack_scope.HELD
        )
    return {
        **_report(scope),
        "guard": {"checked": checked, "held": held if checked else None},
        "recall": "A pack is a file. Once it has left it cannot be recalled.",
    }


def ask_owners(context: ServiceContext, request: ExportRequest) -> dict[str, Any]:
    scope = _scope(context, request)
    parts = [
        entry
        for entry in scope.left_out
        if entry["code"] == pack_scope.NEEDS_APPROVAL and entry.get("owner")
    ]
    audience = pack_approvals.audiences(_recipients(request))
    identity = current_identity()
    if scope.composed and parts and identity is not None and not identity.is_person:
        raise CompositionNeedsOwner(scope.name)
    asked = pack_approvals.request(context, scope.kb_id, parts, audience)
    return {"asked": asked, "waiting": parts, "audience": audience}


def start_export(context: ServiceContext, jobs: Any, request: ExportRequest) -> dict[str, Any]:
    scope = _scope(context, request)
    if not scope.documents:
        first = scope.left_out[0]["reason"] if scope.left_out else "it holds no documents"
        raise NothingToShare(first)
    target = f"pack:{scope.kb_id}"
    running = jobs.active_snapshot_for(target)
    if running:
        return {**running, "job_id": running["id"], "reused": "running"}
    _require_space(context, scope, request.vectors)
    try:
        pair = keys.region_key(context.config, context.state, keys.SIGNING)
    except PackFault as fault:
        raise from_fault(fault) from fault
    job = jobs.create(KIND, f"Packing {scope.name}", [target])

    from pheasant.security.authorization import background_target
    from pheasant.telemetry.job_rows import job_target

    observed = job_target(
        lambda: _run(context, jobs, job.id, request, pair),
        "pack:export",
        jobs=jobs,
        job_id=job.id,
        attributes={"action": {"knowledge_base": scope.kb_id}},
    )
    threading.Thread(
        target=background_target(observed), name=f"pheasant-pack-{job.id}", daemon=True
    ).start()
    return {**job.as_dict(), "job_id": job.id, "reused": None, "report": _report(scope)}


def _require_space(context: ServiceContext, scope: pack_scope.Scope, vectors: bool) -> None:
    ids = [artifact_id for _s, _p, artifact_id in scope.documents]
    text = passages = 0
    for start in range(0, len(ids), 5000):
        clause, params = context.state.dialect.in_clause("artifact_id", ids[start : start + 5000])
        row = context.state.rows(
            f"SELECT COALESCE(SUM(octet_length(text)),0) AS size, COUNT(*) AS found FROM chunks "
            f"WHERE {clause}",
            tuple(params),
        )[0]
        text += int(row["size"])
        passages += int(row["found"])
    width = int(context.config.search.embeddings.dimensions or 1536) if vectors else 0
    needed = 2 * text + 2 * passages * width * 4 + 1_000_000
    folder = root(context)
    folder.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if needed > free:
        raise PackTooLarge(needed, free, "the exports volume")


def _scanner(context: ServiceContext, part: pack_scope.Part) -> Any:
    from pheasant.persistence import guard_tables
    from pheasant.security import content_guard as guard
    from pheasant.services import content_guard

    policy = content_guard.policy_of_part(context, part.knowledge_base)
    if not policy.enabled:
        policy = guard.Policy(enabled=True)
    return guard.Scanner(
        policy,
        salt=guard_tables.salt(context.state),
        exception=content_guard._exception_for(part.type),
    )


def _addresses(state: Any, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    by_source: dict[str, list[str]] = defaultdict(list)
    for source, path in pairs:
        by_source[source].append(path)
    for source, paths in by_source.items():
        clause, params = state.dialect.in_clause("relative_path", paths)
        for row in state.rows(
            "SELECT relative_path, origin_url FROM document_stewardship "
            f"WHERE source_name=? AND {clause}",
            (source, *params),
        ):
            if portability.public_address(row["origin_url"]):
                found[(source, str(row["relative_path"]))] = str(row["origin_url"])
    return found


def _nodes(
    context: ServiceContext, ids: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    from pheasant.persistence.graph_codec import node_attrs_dict

    graph = context.config.knowledge_base_id
    clause, params = context.state.dialect.in_clause("node_id", ids)
    own = {
        str(row["node_id"]): node_attrs_dict(row)
        for row in context.state.rows(
            f"SELECT * FROM graph_nodes WHERE kb_id=? AND {clause}", (graph, *params)
        )
    }
    clause, params = context.state.dialect.in_clause("artifact_id", ids)
    sources = sorted({str(node.get("source_id")) for node in own.values()})
    where, extra = context.state.dialect.in_clause("source_id", sources or [""])
    headings: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in context.state.rows(
        f"SELECT * FROM graph_nodes WHERE kb_id=? AND {where} AND type='heading' AND {clause}",
        (graph, *extra, *params),
    ):
        attrs = node_attrs_dict(row)
        headings[str(row["artifact_id"])].append(attrs)
    return own, {
        key: [heading_dict(h) for h in sorted(held, key=lambda h: int(h.get("order") or 0))]
        for key, held in headings.items()
    }


def _documents(
    context: ServiceContext, scope: pack_scope.Scope
) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]], list[str]]]:
    from pheasant.persistence import guard_tables
    from pheasant.services import artifact_scope

    state = context.state
    scanners: dict[str, Any] = {}
    held: dict[str, int] = defaultdict(int)
    unsourced: dict[str, int] = defaultdict(int)
    leaving: set[tuple[str, str]] = set()
    ordered = sorted(
        scope.documents, key=lambda d: (artifact_scope.is_artifacts_source(d[0]), d[0], d[1])
    )
    for start in range(0, len(ordered), BATCH):
        batch = ordered[start : start + BATCH]
        ids = [artifact_id for _s, _p, artifact_id in batch]
        clause, params = state.dialect.in_clause("id", ids)
        rows = {
            str(row["id"]): dict(row)
            for row in state.rows(f"SELECT * FROM artifacts WHERE {clause}", tuple(params))
        }
        clause, params = state.dialect.in_clause("artifact_id", ids)
        chunks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in state.rows(
            f"SELECT * FROM chunks WHERE {clause} ORDER BY artifact_id, chunk_index",
            tuple(params),
        ):
            chunks[str(row["artifact_id"])].append(dict(row))
        nodes, headings = _nodes(context, ids)
        addresses = _addresses(state, [(s, p) for s, p, _id in batch])
        masked = guard_tables.masked_artifacts(state, ids)
        for source, path, artifact_id in batch:
            row = rows.get(artifact_id)
            if row is None:
                continue
            if artifact_scope.is_artifacts_source(source) and not _sources_leave(
                state, path, leaving
            ):
                unsourced[source] += 1
                continue
            node = nodes.get(artifact_id) or {}
            attributes = {
                "headings": headings.get(artifact_id) or [],
                **({"okf": node["okf"]} if node.get("okf") else {}),
                **({"chunk_plan": node["chunk_plan"]} if node.get("chunk_plan") else {}),
            }
            document = {
                "source": source,
                "path": path,
                "type": row["type"],
                "mime_type": row["mime_type"],
                "size_bytes": int(row["size_bytes"] or 0),
                "sha256": row["sha256"],
                "mtime": row["mtime"],
                "git_branch": row["git_branch"],
                "git_commit": row["git_commit"],
                "address": addresses.get((source, path)),
                "masked": artifact_id in masked,
                "acl": row.get("acl") if pack_scope._restricted(row.get("acl")) else None,
                "attributes": json.dumps(attributes, ensure_ascii=False, sort_keys=True),
            }
            passages = [
                {
                    "i": int(chunk["chunk_index"]),
                    "text": chunk["text"],
                    "heading_path": chunk["heading_path"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "page_start": chunk["page_start"],
                    "page_end": chunk["page_end"],
                }
                for chunk in chunks.get(artifact_id, [])
            ]
            if source not in scanners:
                scanners[source] = _scanner(context, scope.parts[source])
            verdict = scanners[source].inspect(to_parsed(source, document, passages))
            if verdict.outcome != "index" or verdict.masked:
                held[source] += 1
                continue
            leaving.add((source, path))
            yield document, passages, [str(c["id"]) for c in chunks.get(artifact_id, [])]
    for counts, code, reason in (
        (held, pack_scope.HELD, "the content guard would mask or hold them today"),
        (unsourced, pack_scope.UNSOURCED, "they cite a document that is not in this pack"),
    ):
        for source, count in sorted(counts.items()):
            scope.leave_out(code, reason, part=scope.parts[source], documents=count)


def _sources_leave(state: Any, path: str, leaving: set[tuple[str, str]]) -> bool:
    found = _SAVED.search(path)
    rows = (
        state.rows("SELECT payload_json FROM saved_artifacts WHERE id=?", (found.group(1),))
        if found
        else []
    )
    if not rows:
        return False
    payload = json.loads(rows[0]["payload_json"] or "{}")
    for citation in payload.get("citations") or []:
        cited = (str(citation.get("source") or ""), str(citation.get("path") or ""))
        if cited in leaving:
            continue
        if citation.get("type") == "web_page" and portability.public_address(citation.get("url")):
            continue
        return False
    return True


def _origin(part: pack_scope.Part) -> dict[str, Any]:
    config = part.config
    found: dict[str, Any] = {"type": part.type}
    if part.type == "pack":
        return dict((config.get("pack") or {}).get("origin") or {"type": "document_folder"})
    for name in ORIGIN_FIELDS:
        if config.get(name):
            found[name] = config[name]
    urls = [url for url in config.get("urls") or [] if portability.public_address(url)]
    if urls and part.type == "web_collection":
        found["urls"] = urls
    clone = (config.get("repo") or {}).get("clone_url")
    if portability.public_address(clone):
        found["clone_url"] = clone
    return found


def _sections(
    scope: pack_scope.Scope, counts: dict[str, int], kept: dict[str, str]
) -> tuple[list, list, dict[str, str]]:
    from pheasant.registry.kb_names import local_name

    named: dict[str, str] = {}
    sections: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for part in sorted(scope.parts.values(), key=lambda p: (p.label or "", p.source)):
        if not counts.get(part.source):
            continue
        key = kept.get(part.source) or _next_key({*kept.values(), *named.values()})
        named[part.source] = key
        if part.label and part.label not in [s["label"] for s in sections]:
            sections.append({"key": f"p{len(sections) + 1}", "label": part.label})
        section = next((s["key"] for s in sections if s["label"] == part.label), None)
        terms = (part.config.get("pack") or {}).get("terms")
        sources.append(
            {
                "key": key,
                "name": local_name(part.source),
                "type": part.type,
                "documents": counts[part.source],
                "origin": _origin(part),
                **({"section": section} if section else {}),
                **({"terms": terms} if terms else {}),
            }
        )
    if not scope.composed:
        for part in scope.parts.values():
            if part.source in named or part.allowed:
                continue
            sources.append(
                {
                    "key": f"n{len(sources) + 1}",
                    "name": local_name(part.source),
                    "type": part.type,
                    "documents": 0,
                    "needs_connection": True,
                }
            )
    return sections, sources, named


def _next_key(taken: set[str]) -> str:
    numbers = [int(key[1:]) for key in taken if key[1:].isdigit()]
    return f"s{max(numbers, default=0) + 1}"


def _vector_space(context: ServiceContext, request: ExportRequest) -> tuple[Any, list | None]:
    from pheasant.search import embedding_selection

    vector = getattr(context.searcher, "vector", None)
    if not request.vectors or vector is None or not context.config.search.embeddings.enabled:
        return None, None
    width = embedding_selection.stored_width(vector)
    held = embedding_selection.status(context.config, context.state, width=width)
    if held["state"] == "reindex_pending":
        return None, None
    return vector, probe.measure(vector.embedder)


def _run(
    context: ServiceContext, jobs: Any, job_id: str, request: ExportRequest, pair: keys.KeyPair
) -> None:
    folder = root(context) / f".work-{job_id}"
    try:
        folder.mkdir(parents=True, exist_ok=True)

        def progress(phase: str, done: int, total: int | None, detail: str = "") -> None:
            jobs.progress(job_id, phase=phase, current=done, total=total, detail=detail)

        result = build(context, request, pair, folder, progress)
        jobs.finish(job_id, "succeeded", result=result)
    except Exception as exc:  # noqa: BLE001 - a background job reports, it cannot raise
        logger.warning("pack export %s failed", job_id, exc_info=True)
        error = from_fault(exc) if isinstance(exc, PackFault) else exc
        jobs.finish(job_id, "failed", error=str(error))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def build(
    context: ServiceContext,
    request: ExportRequest,
    pair: keys.KeyPair,
    folder: Path,
    progress: Callable[..., None],
    release: Any = None,
) -> dict[str, Any]:
    vector, measured = _vector_space(context, request)
    from pheasant.persistence import guard_tables

    state = context.state
    guard_tables.salt(state)
    writer = layers.LayerWriter(folder)
    vectors = layers.VectorWriter(folder) if vector is not None and measured else None
    counts: dict[str, int] = defaultdict(int)
    sample: list[tuple[str, list[float]]] = []
    with state.conn:
        state.backend.begin_snapshot()
        scope = _scope(context, request)
        total = len(scope.documents)
        for document, passages, ids in _documents(context, scope):
            counts[document["source"]] += 1
            writer.add(document, passages)
            if vectors is not None and ids:
                stored = vector.store.vectors_for(ids)
                for chunk_id, passage in zip(ids, passages, strict=True):
                    if chunk_id in stored:
                        vectors.add(_text_hash(passage["text"]), stored[chunk_id])
                        if len(sample) < OWN_SAMPLE:
                            sample.append((passage["text"], stored[chunk_id]))
            if writer.documents % 20 == 0:
                progress("reading", writer.documents, total, document["path"])
    if release is not None:
        release.carry(scope, writer, vectors, counts)
    if not writer.documents:
        raise NothingToShare(
            scope.left_out[0]["reason"] if scope.left_out else "it holds no documents"
        )
    progress("packing", writer.documents, total, "writing layers")
    paths = writer.close()
    sections, sources, named = _sections(scope, counts, release.keys if release else {})
    _rename_sources(folder / container.DOCUMENTS, named)
    added = release.settle(folder, scope, sources, named) if release is not None else {}
    if added is None:
        return {**_report(scope), "unchanged": True}
    spaces = []
    if vectors is not None:
        made = vectors.close()
        if vectors.count and probe.sample_matches(vector.embedder, sample, scope.kb_id):
            paths += made
            embeddings = context.config.search.embeddings
            spaces.append(
                {
                    "layer": 0,
                    "provider": embeddings.provider,
                    "model": embeddings.model,
                    "dimensions": vectors.width,
                    "passages": vectors.count,
                    "probe": [[round(v, 7) for v in row] for row in measured or []],
                }
            )
    recipients = _recipients(request)
    publisher = (request.publisher or context.config.knowledge_base_name or "").strip()[:200]
    manifest = container.canonical(
        {
            "@context": "https://schema.org",
            "type": "KnowledgePack",
            "format": FORMAT,
            "needs": f"pheasant with pack format {FORMAT}",
            "name": scope.name,
            "description": request.description,
            "publisher": publisher,
            "created": now(),
            "private": scope.private,
            "partial": _status(scope) == "partial",
            "terms": {
                "onward": bool(request.onward),
                "licence": request.licence,
                **(release.terms if release is not None else {}),
            },
            "directory": _directory(context) if request.keep_access_lists else None,
            "sections": sections,
            "sources": sources,
            "spaces": spaces,
            "counts": {
                "documents": writer.documents,
                "passages": writer.chunks,
                "characters": writer.characters,
            },
            "layers": [container.layer_entry(path) for path in paths],
            **added,
        }
    )
    progress("packing", writer.documents, total, "signing")
    sealed_to = release.recipients(recipients) if release is not None else recipients
    digest, final = seal(context, folder, manifest, pair, publisher, paths, sealed_to)
    size = final.stat().st_size
    report = _report(scope)
    report["documents"] = writer.documents
    _record(context, scope, digest, final.name, size, pair, bool(recipients), writer, report)
    return {
        **report,
        "digest": digest,
        "bytes": size,
        "passages": writer.chunks,
        "encrypted": bool(recipients),
        "signer": pair.fingerprint,
        "download": f"/knowledge-bases/{scope.kb_id}/packs/{digest}/download",
    }


def seal(
    context: ServiceContext,
    folder: Path,
    manifest: bytes,
    pair: keys.KeyPair,
    publisher: str,
    paths: list[Path],
    recipients: list[tuple[str | None, bytes]],
) -> tuple[str, Path]:
    digest = container.digest_of(manifest)
    signature = keys.sign(pair, manifest, publisher)
    (folder / container.MANIFEST).write_bytes(manifest)
    (folder / container.SIGNATURE).write_bytes(signature)
    partial = folder / "pack.partial"
    with partial.open("wb") as handle:
        if recipients:
            sealed = envelope.SealedWriter(handle, recipients)
            container.write(sealed, manifest, signature, paths)
            sealed.close()
        else:
            container.write(handle, manifest, signature, paths)
        handle.flush()
        os.fsync(handle.fileno())
    final = root(context) / f"{digest}{EXTENSION}"
    os.replace(partial, final)
    return digest, final


def _directory(context: ServiceContext) -> str | None:
    return str(context.config.security.entra.tenant_id or "") or None


def _text_hash(text: str) -> str:
    return container.digest_of(text.encode("utf-8"))


def _rename_sources(path: Path, named: dict[str, str]) -> None:
    layers.rename_sources(path, named)


def _record(
    context: ServiceContext,
    scope: pack_scope.Scope,
    digest: str,
    name: str,
    size: int,
    pair: keys.KeyPair,
    encrypted: bool,
    writer: layers.LayerWriter,
    report: dict[str, Any],
) -> None:
    context.state.execute(
        "INSERT INTO pack_versions(digest, kb_id, name, file, size_bytes, signer, encrypted, "
        "documents, passages, report_json, created_by, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(digest) DO NOTHING",
        (
            digest,
            scope.kb_id,
            scope.name,
            name,
            size,
            pair.fingerprint,
            int(encrypted),
            writer.documents,
            writer.chunks,
            json.dumps(report),
            pack_approvals.me(),
            now(),
        ),
    )
    audit.record(
        context.state,
        "pack.exported",
        "knowledge_base",
        scope.kb_id,
        knowledge_base=scope.kb_id,
        details={"digest": digest, "documents": writer.documents, "encrypted": encrypted},
    )


def _readable_kb(context: ServiceContext, knowledge_base: str | None) -> str:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, knowledge_base)
    return cut.kb_id if cut is not None else context.knowledge_base(knowledge_base)


def _versions(context: ServiceContext, knowledge_base: str | None) -> tuple[str, list[dict]]:
    kb_id = _readable_kb(context, knowledge_base)
    who = pack_approvals.me()
    limited = _is_composition(context, kb_id)
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM pack_versions WHERE kb_id=? ORDER BY created_at DESC, digest", (kb_id,)
        )
    ]
    if limited and who is not None:
        rows = [row for row in rows if str(row["created_by"] or "").lower() == who]
    return kb_id, rows


def _is_composition(context: ServiceContext, kb_id: str) -> bool:
    from pheasant.services import fluid_cut

    return fluid_cut.is_virtual(context, kb_id)


def versions(context: ServiceContext, knowledge_base: str | None) -> dict[str, Any]:
    kb_id, rows = _versions(context, knowledge_base)
    return {
        "knowledge_base": kb_id,
        "packs": [
            {
                "digest": row["digest"],
                "name": row["name"],
                "bytes": int(row["size_bytes"]),
                "signer": row["signer"],
                "encrypted": bool(row["encrypted"]),
                "documents": int(row["documents"]),
                "passages": int(row["passages"]),
                "created_at": row["created_at"],
                "created_by": row["created_by"],
                "available": (root(context) / str(row["file"])).is_file(),
                "download": f"/knowledge-bases/{kb_id}/packs/{row['digest']}/download",
            }
            for row in rows
        ],
    }


def download(context: ServiceContext, knowledge_base: str | None, digest: str) -> tuple[Path, str]:
    _, rows = _versions(context, knowledge_base)
    row = next((row for row in rows if row["digest"] == digest), None)
    path = root(context) / str(row["file"]) if row else None
    if row is None or path is None or not path.is_file():
        raise UnknownPack(digest)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(row["name"])).strip("-") or "knowledge-base"
    return path, f"{safe}-{digest[:8]}{EXTENSION}"


def delete(context: ServiceContext, knowledge_base: str | None, digest: str) -> dict[str, Any]:
    kb_id, rows = _versions(context, knowledge_base)
    row = next((row for row in rows if row["digest"] == digest), None)
    if row is None:
        raise UnknownPack(digest)
    held = kb_scope.lifecycle_row(context.state, kb_id)
    if held is not None:
        from pheasant.services.knowledge_bases import _require_manager

        _require_manager(held)
    (root(context) / str(row["file"])).unlink(missing_ok=True)
    context.state.execute("DELETE FROM pack_versions WHERE digest=?", (digest,))
    audit.record(
        context.state,
        "pack.deleted",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"digest": digest},
    )
    return {"knowledge_base": kb_id, "digest": digest, "deleted": True}


def address(context: ServiceContext) -> dict[str, Any]:
    try:
        opening = keys.region_key(context.config, context.state, keys.OPENING)
        signing = keys.region_key(context.config, context.state, keys.SIGNING)
    except PackFault as fault:
        raise from_fault(fault) from fault
    return {"address": keys.address_of(opening.public), "signing_fingerprint": signing.fingerprint}
