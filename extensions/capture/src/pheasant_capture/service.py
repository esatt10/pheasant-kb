from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pheasant.security.authorization import allowed, granted, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, composed_storage, ingestion, kb_scope
from pheasant.services.errors import DocumentNotFound, InvalidRequest, ServiceError

SOURCE = "captures"
FOLDERS = {"capture": "captures", "added": "added", "trail": "trail", "agent": "agents"}
ORIGINS = tuple(FOLDERS)
MAX_HIGHLIGHTS = 200
MAX_LIST = 500
FOLLOW_UP_SECONDS = 120.0
STRIPPED_TAGS = ("input", "textarea", "select", "form", "button", "option")
TRACKING = re.compile(r"^(utm_[a-z]+|fbclid|gclid|mc_eid|mc_cid|igshid|ref_src)$", re.I)


class CaptureNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_CAPTURE"

    def __init__(self, capture_id: str) -> None:
        super().__init__(f"Unknown capture: {capture_id}")
        self.capture_id = capture_id


@dataclass(frozen=True)
class Highlight:
    exact: str
    prefix: str = ""
    suffix: str = ""
    note: str = ""


@dataclass(frozen=True)
class CaptureRequest:
    url: str
    title: str = ""
    html: str | None = None
    markdown: str | None = None
    text: str | None = None
    note: str = ""
    highlights: list[Highlight] = field(default_factory=list)
    origin: str = "capture"
    knowledge_base: str | None = None
    private: bool | None = None
    folder: str | None = None


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _principal() -> str:
    identity = current_identity()
    principal = (identity.principal or "").strip().lower() if identity is not None else ""
    return principal or "local"


def normalize_url(url: str) -> str:
    raw = str(url or "").strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https", "file") or not (parts.netloc or scheme == "file"):
        raise InvalidRequest("url must be an http or https address")
    host = (parts.hostname or "").lower()
    port = parts.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    query = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)
    )
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def clean_html(html: str) -> str:
    try:
        from bs4 import BeautifulSoup
    except ModuleNotFoundError:
        cleaned = html
        for tag in STRIPPED_TAGS:
            cleaned = re.sub(rf"<{tag}\b[\s\S]*?</{tag}\s*>", " ", cleaned, flags=re.I)
            cleaned = re.sub(rf"<{tag}\b[^>]*>", " ", cleaned, flags=re.I)
        return re.sub(
            r"<([a-z0-9]+)\b[^>]*contenteditable[\s\S]*?</\1\s*>", " ", cleaned, flags=re.I
        )
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(list(STRIPPED_TAGS)):
        tag.decompose()
    for tag in soup.select("[contenteditable]"):
        if str(tag.get("contenteditable", "")).lower() != "false":
            tag.decompose()
    return str(soup)


def page_text(request: CaptureRequest) -> str:
    from pheasant.ingestion.html_text import extract_html_text

    if request.markdown:
        return request.markdown.strip()
    if request.html:
        return extract_html_text(clean_html(request.html).encode("utf-8"), strip_chrome=True)
    return str(request.text or "").strip()


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:60] or "page"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.strip().splitlines())


def build_document(request: CaptureRequest, url_norm: str, captured_at: str, body: str) -> str:
    title = request.title.strip() or url_norm
    head = {
        "url": request.url.strip(),
        "title": title,
        "captured_at": captured_at,
        "origin": request.origin,
        "note": request.note.strip(),
    }
    lines = ["---", *(f"{key}: {json.dumps(value)}" for key, value in head.items()), "---", ""]
    lines += [f"# {title}", "", f"<{request.url.strip()}>", ""]
    if request.note.strip():
        lines += ["## Note", "", request.note.strip(), ""]
    if request.highlights:
        lines += ["## Highlights", ""]
        for number, mark in enumerate(request.highlights, start=1):
            lines += [f"### Highlight {number}", "", _quote(mark.exact), ""]
            if mark.note.strip():
                lines += [mark.note.strip(), ""]
    if body:
        lines += ["## Page", "", body, ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def _identity_of(kb_id: str, principal: str, url_norm: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(f"{principal}\x1f{url_norm}".encode()).hexdigest()
    capture_id = "cap_" + hashlib.sha256(f"{kb_id}\x1f{digest}".encode()).hexdigest()[:24]
    return capture_id, f"capture:{digest}", digest[:10]


def _row(context: ServiceContext, capture_id: str) -> dict[str, Any] | None:
    rows = context.state.rows("SELECT * FROM capture_items WHERE capture_id=?", (capture_id,))
    return dict(rows[0]) if rows else None


def _owned(context: ServiceContext, capture_id: str) -> dict[str, Any]:
    row = _row(context, capture_id)
    if row is None or row.get("deleted_at") or row["principal"] != _principal():
        raise CaptureNotFound(capture_id)
    return row


def _owner_acting(context: ServiceContext, kb_id: str) -> Any:
    from contextlib import nullcontext

    from pheasant.services import private_visibility

    if allowed("sources.manage") or not private_visibility.owns_private_kb(context, kb_id):
        return nullcontext()
    return granted("sources.manage")


def _record_event(
    context: ServiceContext, kb_id: str, origin: str, started: float, error: str | None
) -> None:
    try:
        context.state.execute(
            "INSERT INTO capture_events(kb_id, principal, origin, at, ok, duration_ms, error_code)"
            " VALUES(?,?,?,?,?,?,?)",
            (
                kb_id,
                _principal(),
                origin,
                time.time(),
                0 if error else 1,
                (time.monotonic() - started) * 1000.0,
                error,
            ),
        )
    except Exception:  # noqa: BLE001 - a telemetry row never fails a capture
        pass


def _check(request: CaptureRequest) -> None:
    if request.origin not in ORIGINS:
        raise InvalidRequest(f"origin is one of {', '.join(ORIGINS)}")
    if len(request.highlights) > MAX_HIGHLIGHTS:
        raise InvalidRequest(f"at most {MAX_HIGHLIGHTS} highlights per capture")
    if any(not str(mark.exact or "").strip() for mark in request.highlights):
        raise InvalidRequest("each highlight needs its exact text")
    if request.private:
        from pheasant.persistence import private_scope
        from pheasant.services.errors import PrivateNeedsRowSecurity

        if not private_scope.enforced():
            raise PrivateNeedsRowSecurity()


def capture(context: ServiceContext, request: CaptureRequest) -> dict[str, Any]:
    require_permission("knowledge.use")
    started = time.monotonic()
    kb_id = context.config.knowledge_base_id
    try:
        _check(request)
        url_norm = normalize_url(request.url)
        with composed_storage.opened(context, request.knowledge_base, writing=True):
            kb_id = ingestion.resolve_write_kb(context, request.knowledge_base)
            result = _capture(context, request, url_norm, kb_id)
    except ServiceError as exc:
        _record_event(context, kb_id, request.origin, started, exc.code)
        raise
    except ValueError as exc:
        _record_event(
            context, kb_id, request.origin, started, getattr(exc, "code", "INVALID_REQUEST")
        )
        raise
    _record_event(context, kb_id, request.origin, started, None)
    return result


def _reanchored(context: ServiceContext, capture_id: str, body: str) -> list[Highlight]:
    from pheasant_capture.highlights import anchor

    kept = []
    for mark in context.state.rows(
        "SELECT exact, prefix, suffix, note FROM capture_highlights WHERE capture_id=?"
        " ORDER BY seq",
        (capture_id,),
    ):
        found = anchor(body, mark["exact"], mark["prefix"] or "", mark["suffix"] or "")
        if found is not None:
            kept.append(
                Highlight(
                    exact=mark["exact"] if found[1] == "exact" else found[0],
                    prefix=mark["prefix"] or "",
                    suffix=mark["suffix"] or "",
                    note=mark["note"] or "",
                )
            )
    return kept


def _capture(
    context: ServiceContext, request: CaptureRequest, url_norm: str, kb_id: str
) -> dict[str, Any]:
    body = page_text(request)
    if not body and not request.highlights and not request.note.strip():
        raise InvalidRequest("a capture needs the page, a highlight or a note")
    principal = _principal()
    capture_id, key, short = _identity_of(kb_id, principal, url_norm)
    existing = _row(context, capture_id)
    live = existing if existing and not existing.get("deleted_at") else None
    captured_at = str(live["captured_at"]) if live else _now()
    if live and body and not request.highlights:
        request = replace(request, highlights=_reanchored(context, capture_id, body))
    content = build_document(request, url_norm, captured_at, body).encode("utf-8")
    sha = hashlib.sha256(content).hexdigest()
    if live and live["sha256"] == sha:
        return _view(context, live, duplicate=True)
    host = (urlsplit(url_norm).hostname or "local").replace(":", "-")
    relative = (
        str(existing["relative_path"])
        if existing
        else (
            f"{request.folder or FOLDERS[request.origin] + '/' + host}/"
            f"{_slug(request.title or urlsplit(url_norm).path)}-{short}.md"
        )
    )
    ingestion.check_content_guard(context, kb_id, relative, content)
    landed = ingestion.submit(
        context,
        ingestion.SubmissionRequest(
            items=[
                ingestion.SubmissionItem(
                    relative_path=relative,
                    content=content,
                    idempotency_key=key,
                    metadata={
                        "origin": request.origin,
                        "url": request.url.strip(),
                        "capture_id": capture_id,
                    },
                )
            ],
            source_name=SOURCE,
            knowledge_base=kb_id,
            submission_id=f"capture-{capture_id}-{sha[:12]}",
        ),
    )
    if landed["rejected"]:
        rejected = landed["rejected"][0]
        raise InvalidRequest(
            str(
                (rejected.get("detail") or {}).get("reason")
                or rejected.get("error_code")
                or "rejected"
            )
        )
    receipt = landed["accepted"][0]
    source = str(landed["source_name"])
    sync = _start_sync(context, kb_id, source)
    visibility = (sync or {}).get("visibility") or landed.get("visibility")
    now = _now()
    version = (int(existing["version"]) + 1) if existing else 1
    params = (
        kb_id,
        source,
        relative,
        principal,
        request.origin,
        request.url.strip(),
        url_norm,
        request.title.strip(),
        request.note.strip(),
        key,
        str(receipt["receipt_id"]),
        sha,
        version,
        len(request.highlights),
        json.dumps(visibility) if visibility else None,
        captured_at,
        now,
    )
    with context.state.conn:
        context.state.conn.execute(
            "INSERT INTO capture_items(kb_id, source_id, relative_path, principal, origin, url,"
            " url_norm, title, note, idempotency_key, receipt_id, sha256, version, highlights,"
            " visibility_json, captured_at, updated_at, capture_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(capture_id) DO UPDATE SET origin=excluded.origin, url=excluded.url,"
            " title=excluded.title, note=excluded.note, receipt_id=excluded.receipt_id,"
            " sha256=excluded.sha256, version=excluded.version, highlights=excluded.highlights,"
            " visibility_json=excluded.visibility_json, captured_at=excluded.captured_at,"
            " updated_at=excluded.updated_at, deleted_at=NULL",
            (*params, capture_id),
        )
        context.state.conn.execute(
            "INSERT INTO capture_versions(capture_id, version, source_id, sha256, saved_at)"
            " VALUES(?,?,?,?,?) ON CONFLICT(capture_id, version) DO NOTHING",
            (capture_id, version, source, sha, now),
        )
        context.state.conn.execute(
            "DELETE FROM capture_highlights WHERE capture_id=?", (capture_id,)
        )
        for seq, mark in enumerate(request.highlights):
            context.state.conn.execute(
                "INSERT INTO capture_highlights(capture_id, seq, source_id, exact, prefix,"
                " suffix, note)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    capture_id,
                    seq,
                    source,
                    mark.exact.strip(),
                    mark.prefix,
                    mark.suffix,
                    mark.note.strip(),
                ),
            )
    if request.private is not None:
        _set_private(context, kb_id, source, relative, request.private)
    row = _row(context, capture_id) or {}
    return _view(context, row, duplicate=False, sync=sync)


def _start_sync(context: ServiceContext, kb_id: str, source: str) -> dict[str, Any] | None:
    if context.indexing is None:
        return None
    started = _try_sync(context, kb_id, source)
    if started is not None and started.get("status") == "already_syncing":
        from pheasant.security.authorization import background_target

        threading.Thread(
            target=background_target(lambda: _follow_up(context, kb_id, source)),
            name="capture-follow-up",
            daemon=True,
        ).start()
    return started


def _try_sync(context: ServiceContext, kb_id: str, source: str) -> dict[str, Any] | None:
    try:
        with kb_scope.bound_owner(context.state, kb_id), _owner_acting(context, kb_id):
            return context.indexing.start_sync(source)
    except (ServiceError, ValueError, OSError):
        return None


def _follow_up(context: ServiceContext, kb_id: str, source: str) -> None:
    deadline = time.monotonic() + FOLLOW_UP_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.5)
        answer = _try_sync(context, kb_id, source)
        if answer is None or answer.get("status") != "already_syncing":
            return


def _set_private(
    context: ServiceContext, kb_id: str, source: str, relative: str, private: bool
) -> dict[str, Any]:
    from pheasant.services import private_visibility

    configured = context.config.knowledge_base_id
    bare = (
        source.split("~", 1)[1] if kb_scope.owner_of(source, configured) != configured else source
    )
    return private_visibility.set_visibility(
        context,
        private_visibility.VisibilityRequest(
            target="document", knowledge_base=kb_id, source=bare, path=relative, private=private
        ),
    )


def _is_private(context: ServiceContext, row: dict[str, Any]) -> bool:
    from pheasant.persistence import private_scope

    lifecycle = kb_scope.lifecycle_row(context.state, str(row["kb_id"])) or {}
    if lifecycle.get("visibility") == "private":
        return True
    try:
        marks = private_scope.marks(context.state, str(row["kb_id"]))
    except Exception:  # noqa: BLE001 - a store without marks holds nothing private
        return False
    return any(
        m["source_id"] == row["source_id"]
        and str(row["relative_path"]).startswith(str(m["path_prefix"]))
        for m in marks
    )


def _receipt(context: ServiceContext, row: dict[str, Any]) -> dict[str, Any]:
    from pheasant.persistence import receipts

    held = receipts.get(context.state, str(row["kb_id"]), str(row["idempotency_key"]))
    return ingestion.public_receipt(held)


def _view(
    context: ServiceContext, row: dict[str, Any], *, duplicate: bool = False, sync: Any = None
) -> dict[str, Any]:
    raw = row.get("visibility_json")
    return {
        "capture_id": row["capture_id"],
        "knowledge_base": row["kb_id"],
        "source": row["source_id"],
        "path": row["relative_path"],
        "origin": row["origin"],
        "url": row["url"],
        "title": row["title"],
        "note": row["note"],
        "highlights": int(row.get("highlights") or 0),
        "version": int(row["version"]),
        "captured_at": row["captured_at"],
        "updated_at": row["updated_at"],
        "private": _is_private(context, row),
        "receipt": _receipt(context, row),
        "visibility": json.loads(raw) if raw else None,
        "duplicate": duplicate,
        **({"sync": sync} if sync is not None else {}),
    }


def list_captures(
    context: ServiceContext,
    *,
    origin: str | None = None,
    url: str | None = None,
    knowledge_base: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    if origin is not None and origin not in ORIGINS:
        raise InvalidRequest(f"origin is one of {', '.join(ORIGINS)}")
    clauses, params = ["principal=?", "deleted_at IS NULL"], [_principal()]
    if origin:
        clauses.append("origin=?")
        params.append(origin)
    if url:
        clauses.append("url_norm=?")
        params.append(normalize_url(url))
    if knowledge_base:
        clauses.append("kb_id=?")
        with composed_storage.opened(context, knowledge_base):
            params.append(context.knowledge_base(knowledge_base))
    bounded = max(1, min(int(limit or 50), MAX_LIST))
    rows = context.state.rows(
        f"SELECT * FROM capture_items WHERE {' AND '.join(clauses)}"
        " ORDER BY updated_at DESC, capture_id LIMIT ?",
        (*params, bounded),
    )
    return {"captures": [_view(context, dict(r)) for r in rows], "count": len(rows)}


def get_capture(context: ServiceContext, capture_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _owned(context, capture_id)
    marks = context.state.rows(
        "SELECT seq, exact, prefix, suffix, note FROM capture_highlights"
        " WHERE capture_id=? ORDER BY seq",
        (capture_id,),
    )
    versions = context.state.rows(
        "SELECT version, sha256, saved_at FROM capture_versions"
        " WHERE capture_id=? ORDER BY version",
        (capture_id,),
    )
    return {
        **_view(context, row),
        "highlight_items": [dict(m) for m in marks],
        "versions": [dict(v) for v in versions],
    }


def set_capture_private(context: ServiceContext, capture_id: str, private: bool) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _owned(context, capture_id)
    kb_id = str(row["kb_id"])
    with composed_storage.as_owner(context, kb_id):
        _set_private(
            context, kb_id, str(row["source_id"]), str(row["relative_path"]), bool(private)
        )
    return _view(context, row)


def delete_capture(context: ServiceContext, capture_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    from pheasant.services import archive

    row = _owned(context, capture_id)
    kb_id = str(row["kb_id"])
    request = archive.ArchiveRequest(
        documents=[str(row["relative_path"])],
        knowledge_base=kb_id,
        source_name=str(row["source_id"]),
        actor=_principal(),
    )
    with composed_storage.as_owner(context, kb_id), _owner_acting(context, kb_id):
        try:
            removed = archive.archive_documents(context, request)
        except DocumentNotFound:
            _await_index(context, row)
            removed = archive.archive_documents(context, request)
    context.state.execute(
        "UPDATE capture_items SET deleted_at=? WHERE capture_id=?", (_now(), capture_id)
    )
    return {"capture_id": capture_id, "deleted": True, "archive": removed}


def _await_index(context: ServiceContext, row: dict[str, Any]) -> None:
    from pheasant.services import visibility

    raw = row.get("visibility_json")
    if raw:
        visibility.wait_for_visible(
            context, json.loads(raw), knowledge_base=str(row["kb_id"]), timeout_seconds=50
        )


def add_page(
    context: ServiceContext,
    url: str,
    markdown: str,
    knowledge_base: str | None = None,
    title: str = "",
) -> dict[str, Any]:
    return capture(
        context,
        CaptureRequest(
            url=url, markdown=markdown, title=title, origin="added", knowledge_base=knowledge_base
        ),
    )


def highlights_of(raw: Any) -> list[Highlight]:
    marks = []
    for item in raw or []:
        if isinstance(item, str):
            marks.append(Highlight(exact=item))
        elif isinstance(item, dict):
            marks.append(
                Highlight(
                    exact=str(item.get("exact") or item.get("text") or ""),
                    prefix=str(item.get("prefix") or ""),
                    suffix=str(item.get("suffix") or ""),
                    note=str(item.get("note") or ""),
                )
            )
        else:
            raise InvalidRequest("a highlight is text or {exact, prefix, suffix, note}")
    return marks


def telemetry(context: ServiceContext, window_hours: float) -> dict[str, Any]:
    since = time.time() - float(window_hours) * 3600.0
    rows = context.state.rows("SELECT ok, duration_ms FROM capture_events WHERE at >= ?", (since,))
    total = len(rows)
    failures = sum(1 for r in rows if not int(r["ok"]))
    durations = sorted(float(r["duration_ms"]) for r in rows)
    p95 = durations[min(len(durations) - 1, int(0.95 * len(durations)))] if durations else None
    return {
        "label": "Captures",
        "admin_tab": "telemetry",
        "count": total,
        "failures": failures,
        "p95_ms": round(p95, 1) if p95 is not None else None,
        "headline": [
            {"label": "Captures", "value": str(total)},
            {"label": "Failures", "value": str(failures)},
            {"label": "p95", "value": f"{p95:.0f} ms" if p95 is not None else "-"},
        ],
    }


def activity(
    context: ServiceContext, knowledge_base: str | None, limit: int
) -> list[dict[str, Any]]:
    clauses, params = ["deleted_at IS NULL", "principal=?"], [_principal()]
    if knowledge_base:
        clauses.append("kb_id=?")
        params.append(knowledge_base)
    rows = context.state.rows(
        f"SELECT * FROM capture_items WHERE {' AND '.join(clauses)}"
        " ORDER BY updated_at DESC LIMIT ?",
        (*params, max(1, min(int(limit or 20), 100))),
    )
    return [
        {
            "id": r["capture_id"],
            "kind": r["origin"],
            "label": f"{'Added' if r['origin'] == 'added' else 'Captured'} "
            f"{r['title'] or r['url']}",
            "source": r["source_id"],
            "state": "done",
            "outcome": "succeeded",
            "clearable": False,
            "origin": r["url"],
            "started_at": r["updated_at"],
            "finished_at": r["updated_at"],
        }
        for r in rows
    ]
