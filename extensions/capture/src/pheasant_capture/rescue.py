from __future__ import annotations

import hashlib
import json
import secrets
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pheasant.persistence import rescued_pages
from pheasant.registry.kb_names import owner_of
from pheasant.security.authorization import granted, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, ingestion
from pheasant.services.errors import InvalidRequest, NotPermitted, ServiceError
from pheasant.sync import change_feed
from pheasant.sync.health import rescue_reasons

CONSUMER = "capture.rescue"
REASONS = frozenset({"http_401", "http_403", "sign_in_page", "script_shell"})
SIGN_IN_REASONS = frozenset({"http_401", "http_403", "sign_in_page"})
TOKEN_SECONDS = 30 * 60
MAX_ITEMS = 2_000
MAX_ITEM_BYTES = 5 * 1024 * 1024
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MANIFEST = "manifest.json"


class BrowserJobNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_BROWSER_JOB"

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Unknown browser job: {job_id}")


class RescueTokenRefused(ServiceError):
    status = 403
    code = "RESCUE_TOKEN_REFUSED"


class ForeignUrlRefused(ServiceError):
    status = 403
    code = "RESCUE_URL_REFUSED"


@dataclass(frozen=True)
class RescuedItem:
    url: str
    html: str | None = None
    markdown: str | None = None
    text: str | None = None
    title: str = ""


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _principal() -> str:
    identity = current_identity()
    principal = (identity.principal or "").strip().lower() if identity is not None else ""
    return principal or "local"


def _display_name() -> str:
    identity = current_identity()
    if identity is None:
        return "local"
    name = str(getattr(identity, "display_name", "") or identity.principal or "local")
    return name.split("@", 1)[0] if "@" in name and " " not in name else name


def _site(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _pages(row: dict[str, Any]) -> list[dict[str, Any]]:
    return json.loads(row["pages_json"] or "[]")


def open_jobs(state: Any, configured_kb: str, changes: list[change_feed.Change]) -> list[str]:
    opened: list[str] = []
    for change in changes:
        if not change.source_id:
            continue
        found = [r for r in rescue_reasons(change.details or {}) if r[2] in REASONS]
        by_site: dict[str, list[dict[str, Any]]] = {}
        for path, url, reason in found:
            by_site.setdefault(_site(url), []).append({"url": url, "path": path, "reason": reason})
        for site, pages in by_site.items():
            job = _upsert(state, configured_kb, change.source_id, site, pages, change.id)
            if job:
                opened.append(job)
    return opened


def _upsert(
    state: Any,
    configured_kb: str,
    source_id: str,
    site: str,
    pages: list[dict[str, Any]],
    event_id: str,
) -> str | None:
    rows = state.rows(
        "SELECT * FROM browser_jobs WHERE source_id=? AND site=? AND status='open'",
        (source_id, site),
    )
    now = _now()
    if rows:
        row = dict(rows[0])
        held = {p["url"]: p for p in _pages(row)}
        for page in pages:
            held[page["url"]] = page
        state.execute(
            "UPDATE browser_jobs SET pages_json=?, event_id=?, updated_at=? WHERE job_id=?",
            (json.dumps(list(held.values())), event_id, now, row["job_id"]),
        )
        return None
    job_id = f"bj-{uuid.uuid4().hex[:16]}"
    kb_id = owner_of(source_id, configured_kb)
    state.execute(
        "INSERT INTO browser_jobs(job_id, kb_id, source_id, site, pages_json, status, event_id,"
        " opened_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (job_id, kb_id, source_id, site, json.dumps(pages), "open", event_id, now, now),
    )
    audit.record(
        state,
        "browser_job.opened",
        "browser_job",
        job_id,
        knowledge_base=kb_id,
        details={"source": source_id, "site": site, "pages": len(pages)},
        actor="region",
    )
    return job_id


def tick(state: Any, configured_kb: str) -> list[str]:
    changes = change_feed.pending(state, configured_kb, CONSUMER)
    if not changes:
        return []
    opened = open_jobs(state, configured_kb, changes)
    last = changes[-1]
    change_feed.advance(state, configured_kb, CONSUMER, (last.finished_at, last.id))
    return opened


def _readable(context: ServiceContext, kb_id: str) -> bool:
    try:
        context.knowledge_base(kb_id)
    except ServiceError:
        return False
    return True


def _job(context: ServiceContext, job_id: str) -> dict[str, Any]:
    rows = context.state.rows("SELECT * FROM browser_jobs WHERE job_id=?", (job_id,))
    if not rows or not _readable(context, str(rows[0]["kb_id"])):
        raise BrowserJobNotFound(job_id)
    return dict(rows[0])


def _visibility(context: ServiceContext, kb_id: str) -> str:
    from pheasant.services import kb_scope

    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    return str(row.get("visibility") or "everyone")


def _view(context: ServiceContext, row: dict[str, Any], detail: bool = False) -> dict[str, Any]:
    pages = _pages(row)
    reasons: dict[str, int] = {}
    for page in pages:
        reasons[page["reason"]] = reasons.get(page["reason"], 0) + 1
    visibility = _visibility(context, str(row["kb_id"]))
    view = {
        "job_id": row["job_id"],
        "knowledge_base": row["kb_id"],
        "source": row["source_id"],
        "site": row["site"],
        "pages": len(pages),
        "reasons": reasons,
        "status": row["status"],
        "every_sync": bool(int(row["every_sync"] or 0)),
        "opened_at": row["opened_at"],
        "updated_at": row["updated_at"],
        "readers": visibility,
        "private_until_checked": visibility != "private",
        "pages_read": int(row["pages_read"] or 0),
        "read_by": row["read_by_name"],
        "read_at": row["read_at"],
    }
    if detail:
        view["urls"] = [{"url": p["url"], "reason": p["reason"]} for p in pages]
    return view


def list_jobs(
    context: ServiceContext,
    *,
    status: str | None = "open",
    knowledge_base: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    clauses, params = [], []
    if status:
        clauses.append("status=?")
        params.append(status)
    if knowledge_base:
        clauses.append("kb_id=?")
        params.append(knowledge_base)
    if source:
        clauses.append("source_id=?")
        params.append(source)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = context.state.rows(
        f"SELECT * FROM browser_jobs {where} ORDER BY updated_at DESC LIMIT 200", tuple(params)
    )
    jobs = [_view(context, dict(r)) for r in rows if _readable(context, str(r["kb_id"]))]
    return {"jobs": jobs, "count": len(jobs)}


def describe_job(context: ServiceContext, job_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    return _view(context, _job(context, job_id), detail=True)


def set_every_sync(context: ServiceContext, job_id: str, on: bool) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _job(context, job_id)
    context.state.execute(
        "UPDATE browser_jobs SET every_sync=?, updated_at=? WHERE job_id=?",
        (1 if on else 0, _now(), job_id),
    )
    audit.record(
        context.state,
        "browser_job.every_sync",
        "browser_job",
        job_id,
        knowledge_base=row["kb_id"],
        details={"every_sync": bool(on)},
    )
    return describe_job(context, job_id)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_token(context: ServiceContext, job_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _job(context, job_id)
    if row["status"] != "open":
        raise InvalidRequest("this browser job is closed")
    urls = [p["url"] for p in _pages(row)]
    token = secrets.token_urlsafe(32)
    issued = time.time()
    context.state.execute(
        "INSERT INTO browser_job_tokens(token_hash, job_id, principal, urls_json, issued_at,"
        " expires_at) VALUES(?,?,?,?,?,?)",
        (_hash(token), job_id, _principal(), json.dumps(urls), issued, issued + TOKEN_SECONDS),
    )
    audit.record(
        context.state,
        "browser_job.started",
        "browser_job",
        job_id,
        knowledge_base=row["kb_id"],
        details={"site": row["site"], "pages": len(urls)},
    )
    return {
        "job_id": job_id,
        "token": token,
        "expires_at": issued + TOKEN_SECONDS,
        "site": row["site"],
        "urls": urls,
    }


def _claim(context: ServiceContext, job_id: str, token: str, urls: list[str]) -> list[str]:
    rows = context.state.rows(
        "SELECT * FROM browser_job_tokens WHERE token_hash=?", (_hash(str(token or "")),)
    )
    if not rows:
        raise RescueTokenRefused("the rescue token is not valid")
    row = dict(rows[0])
    if row["job_id"] != job_id or row["principal"] != _principal():
        raise RescueTokenRefused("the rescue token belongs to another job or person")
    if row["used_at"] is not None:
        raise RescueTokenRefused("the rescue token was already used")
    if float(row["expires_at"]) < time.time():
        raise RescueTokenRefused("the rescue token expired")
    allowed_urls = set(json.loads(row["urls_json"] or "[]"))
    foreign = [u for u in urls if u not in allowed_urls]
    if foreign:
        raise ForeignUrlRefused(f"not a page of this job: {foreign[0]}")
    claimed = context.state.execute_returning(
        "UPDATE browser_job_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL "
        "RETURNING token_hash",
        (time.time(), row["token_hash"]),
    )
    if not claimed:
        raise RescueTokenRefused("the rescue token was already used")
    return sorted(allowed_urls)


def _content(item: RescuedItem) -> tuple[str, str]:
    if item.html is not None:
        from pheasant_capture.service import clean_html

        return clean_html(item.html), "text/html"
    if item.markdown is not None:
        return item.markdown, "text/markdown"
    if item.text is not None:
        return item.text, "text/plain"
    raise InvalidRequest(f"no page text for {item.url}")


def submit_items(
    context: ServiceContext, job_id: str, token: str, items: list[RescuedItem]
) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _job(context, job_id)
    if not items:
        raise InvalidRequest("send at least one page")
    if len(items) > MAX_ITEMS:
        raise InvalidRequest(f"at most {MAX_ITEMS} pages a request")
    _claim(context, job_id, token, [i.url for i in items])
    pages = {p["url"]: p for p in _pages(row)}
    kb_id = str(row["kb_id"])
    shared = _visibility(context, kb_id) != "private"
    stored, refused = [], []
    who, at, principal = _display_name(), _now(), _principal()
    for item in items:
        content, mime = _content(item)
        if len(content.encode("utf-8")) > MAX_ITEM_BYTES:
            refused.append({"url": item.url, "code": "TOO_LARGE"})
            continue
        path = pages[item.url]["path"]
        try:
            ingestion.check_content_guard(context, kb_id, path, content.encode("utf-8"))
        except ServiceError as exc:
            refused.append({"url": item.url, "code": getattr(exc, "code", "REFUSED")})
            continue
        rescued_pages.put(
            context.state,
            source_id=row["source_id"],
            url=item.url,
            content=content,
            mime_type=mime,
            job_id=job_id,
            job_pages=len(pages),
            principal=principal,
            rescued_by=who,
            rescued_at=at,
        )
        private = shared and _mark_private(context, kb_id, row["source_id"], path, principal)
        stored.append({"url": item.url, "path": path, "private": private})
    read = len(
        context.state.rows(
            "SELECT url FROM rescued_pages WHERE source_id=? AND job_id=?",
            (row["source_id"], job_id),
        )
    )
    status = "done" if read >= len(pages) else "open"
    context.state.execute(
        "UPDATE browser_jobs SET pages_read=?, read_by=?, read_by_name=?, read_at=?, status=?,"
        " updated_at=?, closed_at=? WHERE job_id=?",
        (read, principal, who, at, status, at, at if status == "done" else None, job_id),
    )
    audit.record(
        context.state,
        "browser_job.rescued",
        "browser_job",
        job_id,
        knowledge_base=kb_id,
        details={
            "site": row["site"],
            "pages": len(stored),
            "refused": len(refused),
            "at": at,
        },
    )
    sync = _start_sync(context, kb_id, str(row["source_id"])) if stored else None
    return {
        "job_id": job_id,
        "stored": stored,
        "refused": refused,
        "pages_read": read,
        "pages": len(pages),
        "status": status,
        "health": f"{read} of {len(pages)} pages read by {who}'s browser at {at[11:16]}",
        **({"sync": sync} if sync else {}),
    }


def _start_sync(context: ServiceContext, kb_id: str, source: str) -> dict[str, Any] | None:
    if context.indexing is None:
        return None
    try:
        with granted("sources.manage"):
            return context.indexing.start_sync(source)
    except (ServiceError, ValueError, OSError):
        return None


def _mark_private(
    context: ServiceContext, kb_id: str, source_id: str, path: str, principal: str
) -> bool:
    from pheasant.persistence import private_scope

    if not private_scope.enforced():
        return False
    private_scope.mark(
        context.state, kb_id=kb_id, source_id=source_id, path_prefix=path, owner=principal
    )
    private_scope.restamp(context.state, source_ids=[source_id])
    return True


def check_page(context: ServiceContext, job_id: str, url: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    row = _job(context, job_id)
    page = next((p for p in _pages(row) if p["url"] == url), None)
    if page is None:
        raise ForeignUrlRefused(f"not a page of this job: {url}")
    held = context.state.rows(
        "SELECT principal FROM rescued_pages WHERE source_id=? AND url=?",
        (row["source_id"], url),
    )
    if not held or str(held[0]["principal"]) != _principal():
        raise NotPermitted("only the person who read a page checks it")
    from pheasant.persistence import private_scope

    if private_scope.enforced():
        private_scope.unmark(context.state, source_id=row["source_id"], path_prefix=page["path"])
        private_scope.restamp(context.state, source_ids=[row["source_id"]])
    audit.record(
        context.state,
        "browser_job.checked",
        "browser_job",
        job_id,
        knowledge_base=row["kb_id"],
        details={"url": url},
    )
    return {"job_id": job_id, "url": url, "private": False}


def submit_archive(
    context: ServiceContext, job_id: str, token: str, data: bytes, name: str = "rescue.zip"
) -> dict[str, Any]:
    from pheasant.sync import zip_archive

    require_permission("knowledge.use")
    if len(data) > MAX_ARCHIVE_BYTES:
        raise InvalidRequest("the archive is too large")
    if zip_archive.archive_kind(name) is None:
        raise InvalidRequest("send one ZIP archive")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / Path(name).name
        path.write_bytes(data)
        try:
            members = dict(zip_archive.members(path))
            manifest = json.loads(zip_archive.read_member(path, MANIFEST, MAX_ITEM_BYTES))
        except (zip_archive.ArchiveError, KeyError, ValueError) as exc:
            raise InvalidRequest(f"the archive has no readable {MANIFEST}: {exc}") from exc
        items = []
        for entry in manifest.get("pages") or []:
            member, url = str(entry.get("file") or ""), str(entry.get("url") or "")
            if member not in members:
                raise InvalidRequest(f"the archive lists {member} but does not hold it")
            text = zip_archive.read_member(path, member, MAX_ITEM_BYTES).decode("utf-8", "replace")
            kind = "html" if member.lower().endswith((".html", ".htm", ".mhtml")) else "markdown"
            items.append(RescuedItem(url=url, title=str(entry.get("title") or ""), **{kind: text}))
    return submit_items(context, job_id, token, items)


def activity(context: ServiceContext, knowledge_base: str | None, limit: int) -> list[dict]:
    try:
        jobs = list_jobs(context, status=None, knowledge_base=knowledge_base)["jobs"]
    except ServiceError:
        return []
    return [
        {
            "id": job["job_id"],
            "kind": "browser_job",
            "label": f"Needs your browser: {job['pages']} pages of {job['site']}",
            "source": job["source"],
            "state": "waiting" if job["status"] == "open" else "done",
            "outcome": None if job["status"] == "open" else "succeeded",
            "origin": job["site"],
            "started_at": job["opened_at"],
            "finished_at": job["read_at"] if job["status"] != "open" else None,
        }
        for job in jobs[: max(1, int(limit or 20))]
    ]


class RescueBeat:
    def __init__(self, state: Any, configured_kb: str, interval: float = 15.0) -> None:
        import threading

        self.state = state
        self.configured_kb = configured_kb
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="browser-jobs", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                tick(self.state, self.configured_kb)
            except Exception:  # noqa: BLE001 - the next beat reads the feed again
                continue
