from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pheasant.packs import EXTENSION, container, envelope, keys, layers, records, versions
from pheasant.packs.faults import PackFault
from pheasant.services import ServiceContext, audit, pack_scope, packs
from pheasant.services.errors import InvalidRequest, NothingToShare
from pheasant.services.pack_errors import PackNeedsReview, UnknownPack, from_fault

logger = logging.getLogger(__name__)

KIND = "pack_publish"
CHANNEL = "channel"
DELTAS_LISTED = 12
KEPT_RELEASES = 4
AT_END = ("lock", "frozen")
SETTINGS = (
    "recipients",
    "vectors",
    "keep_access_lists",
    "onward",
    "licence",
    "publisher",
    "description",
    "ends_at",
    "at_end",
)


@dataclass
class PublishRequest(packs.ExportRequest):
    ends_at: str | None = None
    at_end: str = "frozen"
    confirm: bool = False


def series_of(context: ServiceContext, kb_id: str) -> dict[str, Any] | None:
    rows = context.state.rows("SELECT * FROM pack_series WHERE kb_id=?", (kb_id,))
    return dict(rows[0]) if rows else None


def redactions(context: ServiceContext, series: str) -> list[dict[str, Any]]:
    return [
        {"document": str(row["document"]), "through": int(row["through"])}
        for row in context.state.rows(
            "SELECT document, through FROM pack_redactions WHERE series=? ORDER BY document",
            (series,),
        )
    ]


def _own(recipients: list[tuple[str | None, bytes]], context: ServiceContext) -> list[Any]:
    if not recipients:
        return []
    mine = keys.region_key(context.config, context.state, keys.OPENING).public
    return [*recipients, *([] if (None, mine) in recipients else [(None, mine)])]


def _path(context: ServiceContext, digest: str) -> Path:
    return packs.root(context) / f"{digest}{EXTENSION}"


def unpacked(context: ServiceContext, digest: str, folder: Path) -> dict[str, Any]:
    path = _path(context, digest)
    if not path.is_file():
        raise UnknownPack(digest)
    folder.mkdir(parents=True)
    with path.open("rb") as handle:
        stream: Any = handle
        if envelope.is_sealed(handle):
            pair = keys.region_key(context.config, context.state, keys.OPENING)
            stream = envelope.SealedReader(handle, pair, None)
        return container.unpack(stream, folder)[0]


class Release:
    def __init__(
        self,
        context: ServiceContext,
        request: PublishRequest,
        held: dict[str, Any] | None,
        work: Path,
    ) -> None:
        self.context = context
        self.request = request
        self.series = str(held["series"]) if held else uuid.uuid4().hex
        self.version = int(held["version"]) + 1 if held else 1
        self.sections: dict[str, dict[str, Any]] = json.loads(held["sections_json"]) if held else {}
        self.keys = {source: str(entry["key"]) for source, entry in self.sections.items()}
        self.previous = str(held["digest"]) if held else None
        self.base = work / "base"
        self.base_manifest: dict[str, Any] = {}
        if self.previous:
            self.base_manifest = unpacked(context, self.previous, self.base)
        self.carried: set[str] = set()
        self.withdrawn: list[str] = []

    @property
    def terms(self) -> dict[str, Any]:
        if not self.request.ends_at:
            return {}
        return {"ends_at": self.request.ends_at, "at_end": self.request.at_end}

    def recipients(self, given: list[tuple[str | None, bytes]]) -> list[Any]:
        return _own(given, self.context)

    def carry(
        self,
        scope: pack_scope.Scope,
        writer: layers.LayerWriter,
        vectors: layers.VectorWriter | None,
        counts: dict[str, int],
    ) -> None:
        gone = set(scope.unavailable)
        wanted = {
            str(entry["key"]): source
            for source, entry in self.sections.items()
            if entry.get("knowledge_base") in gone and not counts.get(source)
        }
        if not wanted:
            return
        readers = [
            layers.VectorReader(self.base, space)
            for space in versions.spaces_of(self.base, self.base_manifest)
            if space.get("dimensions") == self.context.config.search.embeddings.dimensions
            and space.get("model") == self.context.config.search.embeddings.model
        ]
        reader = layers.LayerReader(self.base)
        try:
            for document, chunks in reader.every():
                source = wanted.get(str(document["source"]))
                if source is None:
                    continue
                writer.add(
                    {**{k: v for k, v in document.items() if k != "n"}, "source": source},
                    [{k: v for k, v in chunk.items() if k != "n"} for chunk in chunks],
                )
                counts[source] += 1
                for chunk in chunks if vectors is not None else []:
                    text_hash = versions.text_hash(chunk)
                    for held in readers:
                        if (vector := held.get(text_hash)) is not None:
                            vectors.add(text_hash, vector)
                            break
        finally:
            reader.close()
        for source in wanted.values():
            entry = self.sections[source]
            self.carried.add(source)
            scope.parts[source] = pack_scope.Part(
                str(entry["knowledge_base"]), source, str(entry["type"]), {}, entry.get("label")
            )

    def settle(
        self,
        folder: Path,
        scope: pack_scope.Scope,
        sources: list[dict[str, Any]],
        named: dict[str, str],
    ) -> dict[str, Any] | None:
        held = {str(s["key"]): s for s in self.base_manifest.get("sources") or []}
        for entry in sources:
            source = next((name for name, key in named.items() if key == entry["key"]), None)
            if source in self.carried and entry["key"] in held:
                entry.update(origin=held[entry["key"]].get("origin") or {})
                entry["as_of"] = self.base_manifest.get("created")
        found = versions.content(folder)
        digests = versions.section_digests(found)
        for entry in sources:
            if entry["key"] in digests:
                entry["content"] = digests[entry["key"]]
        self.withdrawn = sorted(set(self.sections) - set(named))
        if self.previous:
            self._review(scope, found, named)
            before = {key: str(s.get("content") or "") for key, s in held.items() if key in digests}
            terms = self.base_manifest.get("terms") or {}
            asked = {
                "onward": bool(self.request.onward),
                "licence": self.request.licence,
                **self.terms,
            }
            if before == digests and not self.withdrawn and terms == asked:
                return None
        self.sections = {
            **self.sections,
            **{
                source: {
                    "key": key,
                    "knowledge_base": scope.parts[source].knowledge_base,
                    "type": scope.parts[source].type,
                    "label": scope.parts[source].label,
                }
                for source, key in named.items()
            },
        }
        return self.fields()

    def fields(self) -> dict[str, Any]:
        rows = self.context.state.rows("SELECT public_key FROM pack_keys WHERE kind='recovery'")
        return {
            "series": {"id": self.series, "version": self.version, "previous": self.previous},
            "redactions": redactions(self.context, self.series),
            **(
                {"recovery_key": keys.fingerprint(keys.unb64(rows[0]["public_key"]))}
                if rows
                else {}
            ),
        }

    def _review(
        self, scope: pack_scope.Scope, found: dict[versions.Place, str], named: dict[str, str]
    ) -> None:
        if not scope.composed or self.request.confirm:
            return
        source_of = {key: source for source, key in named.items()}
        for source, entry in self.sections.items():
            if source not in scope.parts:
                source_of.setdefault(str(entry["key"]), source)
        missing: dict[str, list[str]] = {}
        for key, path in versions.content(self.base):
            source = source_of.get(key)
            if source and (key, path) not in found:
                missing.setdefault(source, []).append(path)
        waiting = []
        for source, paths in missing.items():
            clause, params = self.context.state.dialect.in_clause("relative_path", paths)
            waiting += [
                f"{source}/{row['relative_path']}"
                for row in self.context.state.rows(
                    f"SELECT relative_path FROM artifacts WHERE source_id=? AND {clause}",
                    (source, *params),
                )
            ]
        if waiting:
            raise PackNeedsReview(sorted(waiting))


def _settings(request: PublishRequest) -> dict[str, Any]:
    return {name: getattr(request, name) for name in SETTINGS}


def with_settings(
    context: ServiceContext, kb_id: str, given: dict[str, Any], **extra: Any
) -> PublishRequest:
    held = series_of(context, kb_id)
    stored = json.loads(held["settings_json"]) if held else {}
    known = {field.name for field in fields(PublishRequest)}
    chosen = {**stored, **{k: v for k, v in given.items() if k in known}, **extra}
    return PublishRequest(**{**chosen, "knowledge_base": kb_id})


def _check(request: PublishRequest) -> None:
    if request.at_end not in AT_END:
        raise InvalidRequest(f"at_end is one of {', '.join(AT_END)}")
    if request.ends_at:
        try:
            ends = date.fromisoformat(str(request.ends_at)[:10])
        except ValueError:
            raise InvalidRequest("ends_at is a date, such as 2027-06-30") from None
        if ends <= datetime.now(UTC).date():
            raise InvalidRequest("ends_at is a day in the future")
        request.ends_at = ends.isoformat()


def publish(context: ServiceContext, jobs: Any, request: PublishRequest) -> dict[str, Any]:
    _check(request)
    scope = packs._scope(context, request)
    if not scope.documents:
        first = scope.left_out[0]["reason"] if scope.left_out else "it holds no documents"
        raise NothingToShare(first)
    target = f"pack:{scope.kb_id}"
    running = jobs.active_snapshot_for(target)
    if running:
        return {**running, "job_id": running["id"], "reused": "running"}
    packs._require_space(context, scope, request.vectors)
    try:
        pair = keys.region_key(context.config, context.state, keys.SIGNING)
    except PackFault as fault:
        raise from_fault(fault) from fault
    job = jobs.create(KIND, f"Publishing {scope.name}", [target])
    from pheasant.security.authorization import background_target

    threading.Thread(
        target=background_target(
            lambda: in_job(
                context,
                jobs,
                job.id,
                lambda work, tell: release(context, request, pair, scope.kb_id, work, tell),
            )
        ),
        name=f"pheasant-pack-publish-{job.id}",
        daemon=True,
    ).start()
    return {**job.as_dict(), "job_id": job.id, "reused": None, "report": packs._report(scope)}


def in_job(
    context: ServiceContext, jobs: Any, job_id: str, act: Callable[[Path, Any], dict[str, Any]]
) -> None:
    work = packs.root(context) / f".work-{job_id}"
    try:
        work.mkdir(parents=True, exist_ok=True)

        def tell(phase: str, done: int, total: int | None, detail: str = "") -> None:
            jobs.progress(job_id, phase=phase, current=done, total=total, detail=detail)

        jobs.finish(job_id, "succeeded", result=act(work, tell))
    except Exception as exc:  # noqa: BLE001 - a background job reports, it cannot raise
        logger.warning("pack job %s failed", job_id, exc_info=True)
        error = from_fault(exc) if isinstance(exc, PackFault) else exc
        jobs.finish(job_id, "failed", error=str(error))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def release(
    context: ServiceContext,
    request: PublishRequest,
    pair: keys.KeyPair,
    kb_id: str,
    work: Path,
    tell: Callable[..., None],
) -> dict[str, Any]:
    held = series_of(context, kb_id)
    made = Release(context, request, held, work)
    target = work / "target"
    target.mkdir()
    result = packs.build(context, request, pair, target, tell, made)
    if result.get("unchanged"):
        return {**result, **describe(context, kb_id)}
    delta = _finish(context, made, kb_id, target, result, pair, _settings(request))
    return {
        **result,
        "withdrawn": made.withdrawn,
        "update_bytes": delta,
        **describe(context, kb_id),
    }


def _finish(
    context: ServiceContext,
    made: Release,
    kb_id: str,
    target: Path,
    result: dict[str, Any],
    pair: keys.KeyPair,
    settings: dict[str, Any],
) -> int | None:
    delta: tuple[str, int] | None = None
    if made.previous:
        delta = _delta(context, made, target, pair, settings)
    now = packs.now()
    with context.state.conn:
        context.state.conn.execute(
            "INSERT INTO pack_releases(series, version, digest, size_bytes, base_digest, "
            "delta_digest, delta_bytes, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                made.series,
                made.version,
                result["digest"],
                int(result["bytes"]),
                made.previous,
                delta[0] if delta else None,
                delta[1] if delta else None,
                now,
            ),
        )
        context.state.conn.execute(
            "INSERT INTO pack_series(series, kb_id, version, digest, sections_json, "
            "settings_json, created_by, updated_at) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(series) DO UPDATE SET version=excluded.version, digest=excluded.digest, "
            "sections_json=excluded.sections_json, settings_json=excluded.settings_json, "
            "updated_at=excluded.updated_at",
            (
                made.series,
                kb_id,
                made.version,
                result["digest"],
                json.dumps(made.sections),
                json.dumps(settings),
                packs.pack_approvals.me(),
                now,
            ),
        )
    _drop_old(context, made.series, made.version)
    write_channel(context, made.series)
    audit.record(
        context.state,
        "pack.published",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"version": made.version, "digest": result["digest"]},
    )
    return delta[1] if delta else None


def _delta(
    context: ServiceContext,
    made: Release,
    target: Path,
    pair: keys.KeyPair,
    settings: dict[str, Any],
) -> tuple[str, int]:
    folder = target.parent / "delta"
    folder.mkdir()
    manifest = container.parse_manifest((target / container.MANIFEST).read_bytes())
    paths, told = versions.write_delta(made.base, made.base_manifest, target, manifest, folder)
    raw = container.canonical(
        {
            "@context": "https://schema.org",
            "type": "KnowledgePack",
            "format": versions.DELTA_FORMAT,
            "needs": f"pheasant with pack format {versions.DELTA_FORMAT}",
            "name": manifest.get("name"),
            "publisher": manifest.get("publisher"),
            "created": manifest.get("created"),
            "private": manifest.get("private"),
            "terms": manifest.get("terms"),
            "counts": manifest.get("counts"),
            "sources": [],
            "series": manifest["series"],
            "update": {
                "base": made.previous,
                "digest": container.digest_of((target / container.MANIFEST).read_bytes()),
                **told,
            },
            "layers": [container.layer_entry(path) for path in paths],
        }
    )
    recipients = _own([keys.parse_recipient(r) for r in settings.get("recipients") or []], context)
    digest, final = packs.seal(
        context, folder, raw, pair, str(manifest.get("publisher") or ""), paths, recipients
    )
    return digest, final.stat().st_size


def _drop_old(context: ServiceContext, series: str, version: int) -> None:
    for row in context.state.rows(
        "SELECT * FROM pack_releases WHERE series=? ORDER BY version", (series,)
    ):
        age = version - int(row["version"])
        if age >= KEPT_RELEASES:
            _path(context, str(row["digest"])).unlink(missing_ok=True)
        if age >= DELTAS_LISTED and row["delta_digest"]:
            _path(context, str(row["delta_digest"])).unlink(missing_ok=True)


def latest_record(context: ServiceContext, series: str) -> bytes:
    rows = context.state.rows("SELECT * FROM pack_series WHERE series=?", (series,))
    if not rows:
        raise UnknownPack(series)
    held = rows[0]
    settings = json.loads(held["settings_json"])
    released = context.state.rows(
        "SELECT * FROM pack_releases WHERE series=? ORDER BY version DESC LIMIT ?",
        (series, DELTAS_LISTED),
    )
    handed = context.state.rows("SELECT * FROM pack_handovers ORDER BY created_at")
    full = released[0]
    pair = keys.region_key(context.config, context.state, keys.SIGNING)
    return records.latest(
        pair,
        {
            "series": series,
            "publisher": settings.get("publisher") or context.config.knowledge_base_name,
            "version": int(held["version"]),
            "digest": str(held["digest"]),
            "redactions": redactions(context, series),
            "ends_at": settings.get("ends_at"),
            "at_end": settings.get("at_end"),
            "withdrawn_keys": [str(r["from_fingerprint"]) for r in handed if int(r["withdrawn"])],
            "handovers": [json.loads(r["statement"]) for r in handed if r["statement"]],
            "full": {"file": str(full["digest"]), "bytes": int(full["size_bytes"])},
            "deltas": [
                {
                    "base": str(row["base_digest"]),
                    "digest": str(row["digest"]),
                    "version": int(row["version"]),
                    "file": str(row["delta_digest"]),
                    "bytes": int(row["delta_bytes"]),
                }
                for row in released
                if row["delta_digest"] and _path(context, str(row["delta_digest"])).is_file()
            ],
        },
    )


def channel_folder(context: ServiceContext, series: str) -> Path:
    return packs.root(context) / CHANNEL / series


def write_channel(context: ServiceContext, series: str) -> None:
    folder = channel_folder(context, series)
    folder.mkdir(parents=True, exist_ok=True)
    raw = latest_record(context, series)
    body = json.loads(raw)["body"]
    wanted = {body["full"]["file"], *(entry["file"] for entry in body["deltas"])}
    for digest in wanted:
        held, target = _path(context, digest), folder / f"{digest}{EXTENSION}"
        if held.is_file() and not target.exists():
            try:
                os.link(held, target)
            except OSError:
                shutil.copyfile(held, target)
    partial = folder / f".{uuid.uuid4().hex}"
    partial.write_bytes(raw)
    os.replace(partial, folder / records.LATEST)
    for path in folder.glob(f"*{EXTENSION}"):
        if path.name.removesuffix(EXTENSION) not in wanted:
            path.unlink(missing_ok=True)


def describe(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    held = series_of(context, kb_id)
    if held is None:
        return {"published": None}
    settings = json.loads(held["settings_json"])
    return {
        "published": {
            "series": held["series"],
            "version": int(held["version"]),
            "digest": held["digest"],
            "updated_at": held["updated_at"],
            "ends_at": settings.get("ends_at"),
            "at_end": settings.get("at_end") if settings.get("ends_at") else None,
            "redactions": len(redactions(context, str(held["series"]))),
            "channel": f"{packs.SUBDIR}/{CHANNEL}/{held['series']}",
            "versions": [
                {
                    "version": int(row["version"]),
                    "digest": row["digest"],
                    "bytes": int(row["size_bytes"]),
                    "update_bytes": row["delta_bytes"],
                    "created_at": row["created_at"],
                    "available": _path(context, str(row["digest"])).is_file(),
                }
                for row in context.state.rows(
                    "SELECT * FROM pack_releases WHERE series=? ORDER BY version DESC",
                    (held["series"],),
                )
            ],
        }
    }


def beat(context: ServiceContext) -> None:
    for row in context.state.rows("SELECT series FROM pack_series"):
        series = str(row["series"])
        held = channel_folder(context, series) / records.LATEST
        try:
            age = datetime.now(UTC).timestamp() - held.stat().st_mtime
        except OSError:
            age = float("inf")
        if age > 24 * 3600:
            write_channel(context, series)
