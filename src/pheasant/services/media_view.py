from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pheasant.media import kinds, records
from pheasant.media.library import library
from pheasant.persistence import media_tables as tables
from pheasant.search import media_hits
from pheasant.services import ServiceContext, content_guard, source_browser
from pheasant.services.errors import InvalidRequest, MediaNotFound

MOST_UNITS = 200
STILL_AS_IS = 8 << 20


@dataclass(frozen=True)
class PlaceRequest:
    document: str
    source_name: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def resolve(context: ServiceContext, request: PlaceRequest) -> dict[str, Any]:
    asked = source_browser.ReadRequest(
        path=request.document,
        source_name=request.source_name,
        knowledge_base=request.knowledge_base,
        principal=request.principal,
        principal_groups=request.principal_groups,
    )
    return dict(source_browser.resolve_document(context, asked))


def still(context: ServiceContext, request: PlaceRequest, name: str) -> dict[str, Any]:
    row = resolve(context, request)
    content_guard.refuse_masked(context, row, "its picture")
    job = tables.job(context.state, str(row["id"]))
    found = library(context.config).find(job["content_id"], name) if job else None
    if found is None or job is None:
        raise MediaNotFound(f"{row['relative_path']} ({name})")
    return {
        "path": found,
        "mime_type": "image/jpeg",
        "etag": f"{job['content_id'][:20]}-{name}",
        "document": str(row["id"]),
        "relative_path": str(row["relative_path"]),
        "source": str(row["source_id"]),
    }


def play(context: ServiceContext, request: PlaceRequest) -> dict[str, Any]:
    row = resolve(context, request)
    content_guard.refuse_masked(context, row, "its recording")
    name = PurePosixPath(str(row["relative_path"])).name
    job = tables.job(context.state, str(row["id"]))
    held = tables.part(context.state, job["content_id"], "playable") if job else None
    if held and held.get("file") and job:
        stem, suffix = Path(held["file"]).stem, Path(held["file"]).suffix
        found = library(context.config).find(job["content_id"], stem, suffix)
        if found is not None:
            mime = "video/mp4" if suffix == ".mp4" else "audio/mp4"
            return {"path": found, "mime_type": mime, "name": name, "etag": job["content_id"]}
    original = source_browser.original_path(row)
    mime = kinds.mime_of(name)
    if original is None or mime is None or not mime.startswith(("video/", "audio/")):
        raise MediaNotFound(f"{row['relative_path']} (nothing here can be played)")
    if original.stat().st_size != int(row["size_bytes"] or 0):
        raise MediaNotFound(f"{row['relative_path']} (the file changed; sync it again)")
    return {"path": original, "mime_type": mime, "name": name, "etag": str(row["sha256"])}


def _playable(context: ServiceContext, row: dict[str, Any], job: dict[str, Any]) -> str | None:
    held = tables.part(context.state, job["content_id"], "playable") or {}
    as_is = held.get("original") or kinds.suffix_of(row["relative_path"]) in kinds.PLAYED_AS_IS
    ready = held.get("file") or (as_is and source_browser.original_path(row))
    if ready and not content_guard.guard_masked(context, str(row["id"])):
        return media_hits.play(str(row["id"]))
    return None


def _inside(place: dict[str, Any], page: int | None, start: int | None, end: int | None) -> bool:
    if page is not None and page not in (place.get("pages") or [place.get("page")]):
        return False
    if start is None and end is None:
        return True
    if "start_ms" not in place or place.get("about"):
        return False
    first = start or 0
    last = first + 1 if end is None else end
    return place["start_ms"] < last and place["end_ms"] > first


def sponsor_segments(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for unit in units:
        found = unit.get("sponsor")
        if not found:
            continue
        same = out and out[-1]["end_ms"] == unit["start_ms"] and out[-1]["mark"] == found["mark"]
        if same:
            out[-1]["end_ms"] = unit["end_ms"]
            continue
        out.append(
            {
                "start_ms": unit["start_ms"],
                "end_ms": unit["end_ms"],
                "sponsor": found.get("sponsor") or "",
                "certainty": found.get("certainty"),
                "mark": found["mark"],
                "by": found.get("by") or "pheasant",
            }
        )
    return out


def progress(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": job["state"],
        "reason": job["reason"],
        "done": job["units_done"],
        "total": job["units_total"],
        "duration_ms": job["duration_ms"],
        "pages": job["pages"],
        "estimate_dollars": round(int(job["estimate_micros"] or 0) / 1e6, 4),
        "spent_dollars": round(int(job["spent_micros"] or 0) / 1e6, 4),
        "next_try_at": job["next_try_at"],
    }


def record(
    context: ServiceContext,
    request: PlaceRequest,
    *,
    page: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    offset: int = 0,
    limit: int = MOST_UNITS,
) -> dict[str, Any]:
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise InvalidRequest("the end of the range must be after its start")
    row = resolve(context, request)
    artifact = str(row["id"])
    held = tables.of_artifact(context.state, artifact)
    job = tables.job(context.state, artifact)
    read = tables.part(context.state, job["content_id"], "record") if job else None
    chosen = [place for place in held if _inside(place, page, start_ms, end_ms)]
    limit = max(1, min(int(limit), MOST_UNITS))
    offset = max(0, int(offset))
    units = [
        {
            **media_hits.public({**place, "artifact_id": artifact}),
            "chunk_id": place["chunk_id"],
            "text": place["text"],
            **({"regions": place["regions"]} if place.get("regions") else {}),
            **({"about": True} if place.get("about") else {}),
        }
        for place in chosen[offset : offset + limit]
    ]
    from pheasant.services import media_links

    kind = (job or {}).get("kind") or kinds.kind_of(str(row["relative_path"]))
    return {
        "document": {
            "id": artifact,
            "source": str(row["source_id"]),
            "path": str(row["relative_path"]),
            "name": PurePosixPath(str(row["relative_path"])).name,
        },
        "kind": kind,
        "read": bool(held),
        "reading": progress(job) if job else None,
        "units": units,
        "total": len(chosen),
        "offset": offset,
        "sponsors": sponsor_segments([p for p in held if p.get("kind") == "moment"]),
        "play": _playable(context, row, job) if job else None,
        **{
            name: read[name]
            for name in ("duration_ms", "service", "language", "speakers")
            if read and read.get(name) is not None
        },
        "notes": [records.NOTES.get(note, note) for note in (read or {}).get("notes") or ()],
        **media_links.beside(context, row, request),
    }


def into_reading(context: ServiceContext, request: Any, read: dict[str, Any]) -> None:
    document = read["document"]
    asked = request.page is not None or request.start is not None or request.end is not None
    kind = kinds.kind_of(str(document["path"]))
    if not asked and (request.as_of or kind is None and not document["path"].endswith(".md")):
        return
    held = tables.of_artifact(context.state, str(document["id"]))
    if not asked and not held:
        return
    told = record(
        context,
        PlaceRequest(
            document=str(document["id"]),
            knowledge_base=request.knowledge_base,
            principal=request.principal,
            principal_groups=request.principal_groups,
        ),
        page=request.page,
        start_ms=None if request.start is None else int(float(request.start) * 1000),
        end_ms=None if request.end is None else int(float(request.end) * 1000),
        limit=MOST_UNITS if asked else 1,
    )
    names = ("kind", "read", "reading", "duration_ms", "service", "speakers", "notes", "play")
    read["media"] = {name: told[name] for name in names if told.get(name) is not None}
    read["media"]["sponsors"] = told["sponsors"]
    if asked:
        if not told["units"]:
            raise InvalidRequest("nothing was read there: name a page or time inside the document")
        read["media"]["parts"] = told["units"]
        read["content"] = "\n\n".join(str(unit["text"]) for unit in told["units"])
        read["content_origin"], read["truncated"] = "extracted", told["total"] > MOST_UNITS
