from __future__ import annotations

import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any
from urllib.parse import urlsplit

from pheasant.media import cards, kinds, link_store
from pheasant.media.library import library
from pheasant.media.trouble import Later, NotConnected, Trouble, Unreadable
from pheasant.persistence import media_link_tables as links
from pheasant.persistence import media_tables as tables
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.url_policy import private_host
from pheasant.services import ServiceContext, audit, kb_scope, media_settings, media_work
from pheasant.services.errors import InvalidRequest, SourceNotFound
from pheasant.web import video_services, video_sites
from pheasant.web.media_fetch import Fetcher

logger = logging.getLogger(__name__)

MANAGES = "sources.manage"
MOST = 25
MOST_NOTE = 2000
VIDEO_BYTES_A_MINUTE = 9 << 20
AUDIO_BYTES_A_MINUTE = 1 << 20

FULL, CAPTIONS, CARD, NO = "full_record", "captions", "link_card", "cannot"
SAYS = {
    FULL: "pheasant fetches the file once, reads its words and picture, and deletes the copy.",
    CAPTIONS: "Your own captions become the words. The video is not downloaded.",
    CARD: "A link card: its title and your timed notes can be searched. The video is not read.",
}


def _fetcher(context: ServiceContext, allow_private: bool) -> Fetcher:
    return Fetcher(allow_private=allow_private, timeout=8.0)


def _estimate(settings: Any, kind: str | None, length: int | None, size: int | None) -> dict | None:
    each = VIDEO_BYTES_A_MINUTE if kind == kinds.VIDEO else AUDIO_BYTES_A_MINUTE
    exact = bool(length)
    minutes = length / 60_000 if length else (size or 0) / each
    if not minutes:
        return None
    dollars = minutes / 60 * settings.speech.dollars_per_hour
    if kind == kinds.VIDEO and settings.recordings == "words_and_picture":
        dollars += minutes / 60 * 0.12
    return {"minutes": round(minutes, 1), "dollars": round(dollars, 4), "exact": exact}


def _refusal(address: str, reason: str) -> dict[str, Any]:
    return {
        "address": address,
        "outcome": NO,
        "readable": False,
        "says": f"This link can't be added: {reason}.",
        "searchable": "Nothing",
        "estimate": None,
    }


def _details(fetcher: Fetcher, link: video_sites.Link) -> dict[str, Any]:
    if link.kind == video_sites.YOUTUBE:
        found = video_services.youtube_details(link.video_id)
        if found:
            return found
    address = link.details_url
    if address:
        body, _ = fetcher.small(address, 1 << 20)
        return video_sites.details(body)
    return {}


def _own(link: video_sites.Link) -> str | None:
    try:
        return video_services.own_captions(link)
    except Trouble as exc:
        logger.warning("captions of %s could not be read: %s", link.url, exc.reason)
        return None


def _file(settings: Any, fetcher: Fetcher, address: str, link: video_sites.Link) -> dict[str, Any]:
    seen = fetcher.look(link.url)
    if seen["mime_type"].startswith("text/"):
        return _refusal(address, "it gives a web page, not a media file")
    size = seen["size_bytes"]
    if size and size > settings.largest_download_mb << 20:
        return _refusal(address, f"it is larger than {settings.largest_download_mb:,} MB")
    kind = kinds.kind_of(link.url.partition("?")[0])
    on = settings.recordings != "off"
    return {
        "outcome": FULL,
        "says": SAYS[FULL]
        if on
        else "Reading recordings is off for this knowledge base, so only its name is searchable.",
        "searchable": "Words, moments and pictures" if on else "Its name",
        "size_bytes": size,
        "etag": seen["etag"],
        "media": kind,
        "estimate": _estimate(settings, kind, None, size) if on else None,
    }


def check_one(
    context: ServiceContext, settings: Any, address: str, *, allow_private: bool
) -> dict[str, Any]:
    link = video_sites.identify(address)
    if link is None:
        return _refusal(address, "it is not a video, a sound file or a video page")
    fetcher = _fetcher(context, allow_private)
    base = {
        "address": address,
        "url": link.url,
        "kind": link.kind,
        "site": link.site,
        "embed": link.embed,
        "title": "",
        "channel": "",
        "duration_ms": None,
        "readable": True,
    }
    try:
        if link.kind == video_sites.DRIVE:
            return {
                **base,
                "outcome": FULL,
                "says": f"{link.site} files are read through your sign-in there.",
                "searchable": "Words, moments and pictures",
                "estimate": None,
                "through": "drive",
            }
        if link.kind == video_sites.FILE:
            return {**base, **_file(settings, fetcher, address, link)}
        try:
            base |= {k: v for k, v in _details(fetcher, link).items() if v}
        except Later as exc:
            base["note"] = f"Its details could not be read yet: {exc.reason}."
        except Unreadable as exc:
            if exc.code in {"http_404", "address"}:
                return {**base, **_refusal(address, exc.reason)}
            base["note"] = f"Its details could not be read: {exc.reason}."
    except Trouble as exc:
        return {**base, **_refusal(address, exc.reason)}
    captions = _own(link)
    if captions:
        return {
            **base,
            "outcome": CAPTIONS,
            "says": SAYS[CAPTIONS],
            "searchable": "Words, with their times",
            "captions": captions,
            "estimate": {"minutes": 0, "dollars": 0.0, "exact": True},
        }
    google = link.kind == video_sites.YOUTUBE and settings.online_video == "google"
    return {
        **base,
        "outcome": CARD,
        "says": SAYS[CARD]
        + (" Google can also read it and give timed notes, if you ask." if google else ""),
        "searchable": "Its title and your notes",
        "google": google,
        "estimate": {"minutes": 0, "dollars": 0.0, "exact": True},
    }


def _addresses(value: Any) -> list[str]:
    said = value.splitlines() if isinstance(value, str) else list(value or [])
    found = list(dict.fromkeys(str(one).strip() for one in said if str(one).strip()))
    if not found:
        raise InvalidRequest("give the address of a video or sound file")
    if len(found) > MOST:
        raise InvalidRequest(f"check at most {MOST} links at a time")
    return found


def _check_all(
    context: ServiceContext, addresses: list[str], kb_id: str, allow_private: bool
) -> list[dict[str, Any]]:
    settings = media_settings.current(context, kb_id)
    with ThreadPoolExecutor(max_workers=min(6, len(addresses))) as pool:
        jobs = [
            pool.submit(
                copy_context().run,
                lambda one=one: check_one(context, settings, one, allow_private=allow_private),
            )
            for one in addresses
        ]
        return [job.result() for job in jobs]


def check(
    context: ServiceContext,
    addresses: Any,
    knowledge_base: str | None = None,
    *,
    allow_private: bool = False,
) -> dict[str, Any]:
    require_permission(MANAGES)
    kb_id = context.knowledge_base(knowledge_base)
    found = _check_all(context, _addresses(addresses), kb_id, allow_private)
    settings = media_settings.current(context, kb_id)
    total = sum((one.get("estimate") or {}).get("dollars") or 0 for one in found)
    return {
        "knowledge_base": kb_id,
        "links": [{k: v for k, v in one.items() if k != "captions"} for one in found],
        "dollars": round(total, 4),
        "needs_approval": total > settings.ask_above_dollars,
    }


def add(
    context: ServiceContext,
    addresses: Any,
    knowledge_base: str | None = None,
    *,
    actor: str | None = None,
    allow_private: bool = False,
    given: dict[str, dict[str, Any]] | None = None,
    start: bool = True,
) -> dict[str, Any]:
    from pheasant.services import knowledge_bases, quick_add
    from pheasant.services.size_guard import require_room

    require_permission(MANAGES)
    kb_id = context.knowledge_base(knowledge_base)
    require_room(context, kb_id)
    knowledge_bases.require_writable(context, kb_id)
    found = _check_all(context, _addresses(addresses), kb_id, allow_private)
    added, refused, sources = [], [], []
    fetcher = _fetcher(context, allow_private)
    for one in found:
        more = (given or {}).get(one["address"]) or {}
        if one["outcome"] == NO:
            refused.append(one)
            continue
        if one.get("through") == "drive":
            request = quick_add.AddTargetRequest(one["url"], knowledge_base=kb_id)
            done = quick_add.add_targets(context, request)
            sources += [source["name"] for source in done["sources"]]
            added.append(one)
            continue
        source = link_store.source_for(context.config, context.state, kb_id)
        captions = one.pop("captions", None) or link_store.caption_text(
            fetcher, more.get("captions")
        )
        links.add(
            context.state,
            source,
            {
                "url": one["url"],
                "kind": one["kind"],
                "site": one["site"],
                "title": one["title"] or more.get("title") or "",
                "channel": one["channel"],
                "duration_ms": one["duration_ms"] or more.get("duration_ms"),
                "captions": captions,
                "words_by": f"its own captions on {one['site']}" if captions else None,
                "etag": one.get("etag"),
                "size_bytes": one.get("size_bytes"),
                "refreshed_at": tables.now(),
                "private_ok": int(
                    allow_private and private_host(urlsplit(one["url"]).hostname or "")
                ),
                "next_check_at": None if one["kind"] == video_sites.FILE else _next(context, kb_id),
            },
            actor,
        )
        sources.append(source)
        added.append({**one, "source": source})
        audit.record(
            context.state,
            "media.link_added",
            "source",
            source,
            knowledge_base=kb_id,
            details={"url": one["url"], "outcome": one["outcome"]},
            actor=actor,
        )
    names = list(dict.fromkeys(sources))
    return {
        "status": "added" if added else "refused",
        "knowledge_base": kb_id,
        "added": added,
        "refused": refused,
        "sources": names,
        "syncs": {name: _sync(context, name) for name in names} if start else {},
    }


def _next(context: ServiceContext, kb_id: str) -> str:
    return links.check_again(media_settings.current(context, kb_id).link_refresh_days)


def _sync(context: ServiceContext, source: str) -> Any:
    if context.indexing is None:
        return None
    return context.indexing.start_sync(source)


def _row_of(context: ServiceContext, row: dict[str, Any]) -> dict[str, Any] | None:
    return links.link(context.state, str(row["source_id"]), str(row.get("path") or ""))


def _readable(context: ServiceContext, ids: Sequence[str], request: Any) -> set[str]:
    from pheasant.services.inventory import reader

    admit = reader(
        context, getattr(request, "principal", None), getattr(request, "principal_groups", None)
    )
    if admit is None or not ids:
        return set(ids)
    rows = context.state.rows(
        "SELECT id, source_id, acl FROM artifacts WHERE id = ANY(?::text[])", (list(ids),)
    )
    return {str(row["id"]) for row in admit(rows)}


def _public_page(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "document": str(row["artifact_id"]),
        "source": str(row["source_id"]),
        "path": str(row.get("relative_path") or ""),
        "url": str(row["page_url"]),
        "title": str(row["page_title"] or row["page_url"]),
    }


def beside(context: ServiceContext, row: dict[str, Any], request: Any) -> dict[str, Any]:
    artifact = str(row["id"])
    out: dict[str, Any] = {}
    held = _row_of(context, row)
    if held is not None:
        link = video_sites.identify(held["url"])
        out["link"] = {
            "url": held["url"],
            "site": held["site"],
            "kind": held["kind"],
            "title": held["title"],
            "channel": held["channel"],
            "duration_ms": held["duration_ms"],
            "embed": link.embed if link else None,
            "problem": held["problem"],
            "notes": links.notes(context.state, held["source_id"], held["url"]),
        }
        pages = links.pages_with(context.state, held["url"])
        seen = _readable(context, [str(p["artifact_id"]) for p in pages], request)
        out["pages"] = [_public_page(p) for p in pages if str(p["artifact_id"]) in seen]
    shown = links.of_page(context.state, artifact)
    if shown:
        out["videos"] = [
            {
                name: one[name]
                for name in ("url", "title", "duration_ms", "state", "how")
                if one[name] not in (None, "")
            }
            | {"document": _document_of(context, str(row["source_id"]), one["url"])}
            for one in shown
        ]
    return out


def _document_of(context: ServiceContext, near: str, url: str) -> str | None:
    from pheasant.registry.kb_names import owner_of

    configured = context.config.knowledge_base_id
    kb_id = owner_of(near, configured)
    rows = context.state.rows(
        "SELECT a.id, a.source_id FROM artifacts a JOIN sources s ON s.id=a.source_id "
        "WHERE s.type=? AND a.path=?",
        (link_store.TYPE, url),
    )
    return next(
        (str(r["id"]) for r in rows if owner_of(str(r["source_id"]), configured) == kb_id), None
    )


def _link_document(context: ServiceContext, request: Any) -> tuple[dict, dict]:
    from pheasant.services import media_view

    row = media_view.resolve(context, request)
    held = _row_of(context, row)
    if held is None:
        raise InvalidRequest(f"{row['relative_path']} was not added by its link")
    return row, held


def note(
    context: ServiceContext, request: Any, at_ms: int, text: str, actor: str | None = None
) -> dict[str, Any]:
    from pheasant.services import media_view

    require_permission(MANAGES)
    said = " ".join(str(text or "").split())
    if not said or len(said) > MOST_NOTE:
        raise InvalidRequest(f"a note has 1 to {MOST_NOTE} characters")
    _row, held = _link_document(context, request)
    length = held["duration_ms"]
    if int(at_ms) < 0 or (length and int(at_ms) > int(length)):
        raise InvalidRequest("the note's time is outside the video")
    if held["kind"] == video_sites.FILE:
        raise InvalidRequest("this video was read, so it needs no notes")
    links.note(context.state, held["source_id"], held["url"], at_ms, said, media_work.who(actor))
    _sync(context, held["source_id"])
    return media_view.record(context, request)


def drop_note(
    context: ServiceContext, request: Any, note_id: str, actor: str | None = None
) -> dict[str, Any]:
    from pheasant.services import media_view

    require_permission(MANAGES)
    _row, held = _link_document(context, request)
    if not links.drop_note(context.state, held["source_id"], held["url"], note_id):
        raise InvalidRequest("that note is not there any more")
    _sync(context, held["source_id"])
    return media_view.record(context, request)


def ask_google(context: ServiceContext, request: Any, actor: str | None = None) -> dict[str, Any]:
    from pheasant.services import media_view

    require_permission(MANAGES)
    _row, held = _link_document(context, request)
    kb_id = kb_scope.resolve(context, None)
    from pheasant.registry.kb_names import owner_of

    kb_id = owner_of(held["source_id"], context.config.knowledge_base_id)
    if media_settings.current(context, kb_id).online_video != "google":
        raise InvalidRequest(
            "An Admin has not let Google read YouTube videos for this knowledge base."
        )
    if held["kind"] != video_sites.YOUTUBE:
        raise InvalidRequest("Google reads public YouTube videos only")
    try:
        rows = video_services.google_notes(held["url"])
    except NotConnected as exc:
        raise InvalidRequest("Connect Google's model first, on the Connections page.") from exc
    except Trouble as exc:
        raise InvalidRequest(f"Google could not read it: {exc.reason}") from exc
    for old in links.notes(context.state, held["source_id"], held["url"]):
        if old["noted_by"] == cards.GOOGLE:
            links.drop_note(context.state, held["source_id"], held["url"], old["id"])
    for one in rows:
        links.note(
            context.state, held["source_id"], held["url"], one["at_ms"], one["text"], cards.GOOGLE
        )
    audit.record(
        context.state,
        "media.google_read",
        "source",
        held["source_id"],
        knowledge_base=kb_id,
        details={"url": held["url"], "notes": len(rows)},
        actor=actor,
    )
    _sync(context, held["source_id"])
    return media_view.record(context, request)


def remove(
    context: ServiceContext,
    urls: Any,
    knowledge_base: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    require_permission(MANAGES)
    kb_id = context.knowledge_base(knowledge_base)
    asked = {(video_sites.identify(one) or one) for one in _addresses(urls)}
    wanted = {one.url if isinstance(one, video_sites.Link) else one for one in asked}
    gone = []
    for source in _sources(context, kb_id, link_store.TYPE):
        held = [r["url"] for r in links.links(context.state, source) if r["url"] in wanted]
        if held:
            links.remove(context.state, source, held)
            gone += held
            audit.record(
                context.state,
                "media.link_removed",
                "source",
                source,
                knowledge_base=kb_id,
                details={"urls": held},
                actor=actor,
            )
            _sync(context, source)
    if not gone:
        raise InvalidRequest("none of those links is in this knowledge base")
    return {"knowledge_base": kb_id, "removed": gone}


def _sources(context: ServiceContext, kb_id: str, kind: str) -> list[str]:
    rows = context.state.rows(
        "SELECT id AS name FROM sources WHERE type=? AND NOT EXISTS "
        "(SELECT 1 FROM removed_sources r WHERE r.source_id=sources.id) ORDER BY id",
        (kind,),
    )
    return [
        str(r["name"]) for r in kb_scope.visible_rows(context, kb_id, [dict(row) for row in rows])
    ]


def found(
    context: ServiceContext, knowledge_base: str | None = None, source_name: str | None = None
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    sources = _sources(context, kb_id, "web_collection")
    if source_name:
        name = kb_scope.require_source(context, kb_id, source_name)
        if name not in sources:
            raise SourceNotFound(source_name)
        sources = [name]
    rows = links.on_pages(context.state, sources=sources, states=[links.FOUND, links.UNREACHED])
    seen = _readable(context, [str(r["artifact_id"]) for r in rows], None)
    settings = media_settings.current(context, kb_id)
    by_url: dict[str, dict[str, Any]] = {}
    for row in rows:
        if str(row["artifact_id"]) not in seen:
            continue
        one = by_url.get(row["url"])
        page = {"document": row["artifact_id"], "url": row["page_url"], "title": row["page_title"]}
        if one is not None:
            one["pages"].append(page)
            continue
        by_url[row["url"]] = {**_offer(settings, row), "pages": [page]}
    return {
        "knowledge_base": kb_id,
        "page_videos": settings.page_videos,
        "videos": [one for one in by_url.values() if one["outcome"] != NO],
        "unreached": [one for one in by_url.values() if one["outcome"] == NO],
    }


def _offer(settings: Any, row: dict[str, Any]) -> dict[str, Any]:
    base = {
        "url": row["url"],
        "title": row["title"],
        "duration_ms": row["duration_ms"],
        "source": local_name(row["source_id"]),
    }
    link = video_sites.identify(row["url"])
    if row["state"] == links.UNREACHED or link is None:
        return {
            **base,
            "site": "",
            "outcome": NO,
            "says": "This page has a video that can't be reached. Paste the video's own link.",
            "estimate": None,
        }
    full = link.kind == video_sites.FILE
    kind = kinds.kind_of(link.url.partition("?")[0]) if full else None
    return {
        **base,
        "site": link.site,
        "outcome": FULL if full else CARD,
        "says": SAYS[FULL if full else CARD],
        "estimate": _estimate(settings, kind, row["duration_ms"], row["size_bytes"])
        if full
        else {"minutes": 0, "dollars": 0.0, "exact": True},
    }


def take_found(
    context: ServiceContext,
    urls: Any,
    knowledge_base: str | None = None,
    *,
    dismiss: bool = False,
    actor: str | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    require_permission(MANAGES)
    kb_id = context.knowledge_base(knowledge_base)
    sources = _sources(context, kb_id, "web_collection")
    wanted = set(_addresses(urls))
    rows = [
        row
        for row in links.on_pages(context.state, sources=sources, states=[links.FOUND])
        if row["url"] in wanted
    ]
    if not rows:
        raise InvalidRequest("none of those videos waits for an answer here")
    chosen = list(dict.fromkeys(str(row["url"]) for row in rows))
    if dismiss:
        links.set_found(context.state, sources, chosen, links.DISMISSED)
        return {"knowledge_base": kb_id, "status": "dismissed", "urls": chosen}
    given = {str(row["url"]): row for row in rows}
    done = add(context, chosen, kb_id, actor=actor, allow_private=allow_private, given=given)
    kept = [one["address"] for one in done["added"]]
    links.set_found(context.state, sources, kept, links.ADDED)
    return done


def search(context: ServiceContext, query: str, most: int = 8) -> dict[str, Any]:
    from pheasant.security import egress

    said = " ".join(str(query or "").split())
    if not said:
        raise InvalidRequest("say what the video is about")
    decision = egress.check(said, destination="video search")
    if not decision.allowed:
        raise InvalidRequest(decision.reason or "that question can't be sent to a video search")
    try:
        hits = video_services.search(decision.query, max(1, min(int(most), 20)))
    except NotConnected:
        return {
            "connected": [],
            "videos": [],
            "says": "No video search is connected. Connect Microsoft Web IQ or YouTube.",
        }
    except Trouble as exc:
        raise InvalidRequest(f"The video search failed: {exc.reason}") from exc
    return {
        "connected": video_services.connected(),
        "videos": [{**hit.as_dict(), "may_add": allowed(MANAGES)} for hit in hits],
        "says": "These results are not kept. Add one to keep its link.",
    }


def size_found(state: Any) -> None:
    for row in links.unsized(state):
        link = video_sites.identify(row["url"])
        size = 0
        if link is not None and link.kind == video_sites.FILE:
            near = urlsplit(row["url"]).hostname == urlsplit(row["page_url"]).hostname
            try:
                seen = Fetcher(allow_private=near, timeout=8.0).look(row["url"])
                size = int(seen["size_bytes"] or 0)
            except Trouble as exc:
                logger.info("the size of %s is not known: %s", row["url"], exc.reason)
        links.sized(state, row["url"], size)


def refresh_due(config: Any, state: Any, resync: Any) -> int:
    from pheasant.media import choices

    fetcher = Fetcher(timeout=8.0)
    changed: set[str] = set()
    rows = links.due(state)
    for row in rows:
        link = video_sites.identify(row["url"])
        settings, _ = choices.for_source(config, state, row["source_id"])
        values: dict[str, Any] = {
            "refreshed_at": tables.now(),
            "next_check_at": links.check_again(settings.link_refresh_days),
            "problem": None,
        }
        try:
            fresh = _details(fetcher, link) if link else {}
            values |= {k: v for k, v in fresh.items() if v}
            if link is not None and row["captions"]:
                values["captions"] = video_services.own_captions(link)
        except Trouble as exc:
            values |= {
                "title": "",
                "channel": "",
                "duration_ms": None,
                "captions": None,
                "problem": f"Its details were deleted because {exc.reason}.",
            }
        if any(row.get(name) != values.get(name, row.get(name)) for name in values):
            links.change(state, row["source_id"], row["url"], **values)
        same = all(
            row[name] == values.get(name, row[name])
            for name in ("title", "channel", "duration_ms", "captions")
        )
        if not same:
            changed.add(str(row["source_id"]))
    for source in changed:
        resync(source, "incremental")
    return len(rows)


def forget_lost(config: Any, state: Any) -> None:
    links.lost_sources(state)
    gone = tables.lost_sources(state)
    if gone:
        library(config).forget(gone)


def as_address(context: ServiceContext, address: str, allow_private: bool) -> dict[str, Any] | None:
    link = video_sites.identify(address)
    if link is None or link.kind == video_sites.DRIVE:
        return None
    settings = media_settings.current(context)
    told = check_one(context, settings, address, allow_private=allow_private)
    told.pop("captions", None)
    readable = bool(told["readable"])
    return {
        "address": address,
        "readable": readable,
        "reason": None if readable else "blocked",
        "message": None if readable else told["says"],
        "detail": told["says"],
        "fix": None if readable else "edit",
        "name": told.get("title") or link.site,
        "type": link_store.TYPE,
        "unchecked": False,
        "files": 1 if readable else None,
        "estimate": None,
        "media": told,
    }


def from_target(context: ServiceContext, address: str, request: Any) -> dict[str, Any] | None:
    link = video_sites.identify(address)
    if link is None or link.kind == video_sites.DRIVE:
        return None
    private = request.transport != "mcp" or bool(context.config.security.allow_agent_private_urls)
    done = add(context, [address], request.knowledge_base, allow_private=private, start=False)
    if done["refused"]:
        raise InvalidRequest(done["refused"][0]["says"])
    return {
        "status": "registered",
        "knowledge_base": done["knowledge_base"],
        "sources": [
            {"name": name, "type": link_store.TYPE, "urls": [link.url]} for name in done["sources"]
        ],
        "extended": [],
        "media": done["added"],
    }
