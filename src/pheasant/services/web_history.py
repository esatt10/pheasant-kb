from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import document_history, time_travel, workspace_scope
from pheasant.security import corpus_policy
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, history
from pheasant.services.errors import InvalidRequest, PastPagesUnavailable

FEATURE = "page_history"
MAX_PAGES = 25


@dataclass(frozen=True)
class PastPagesRequest:
    source_name: str
    as_of: str
    documents: list[str] | None = None
    knowledge_base: str | None = None
    dry_run: bool = False
    principal: str | None = None
    principal_groups: list[str] | None = None


def add_past_pages(context: ServiceContext, request: PastPagesRequest) -> dict[str, Any]:
    require_permission("sources.manage")
    from pheasant.services import kb_scope
    from pheasant.web.exa import CONTENTS, MAX_CONTENTS_PAGES, estimate_micros

    kb_id = context.knowledge_base(request.knowledge_base)
    instant = history.instant_of(context, request.as_of)
    if instant is None:
        raise InvalidRequest("as_of must say which date to read the pages as of")
    kb_scope.require_source(context, kb_id, request.source_name)
    wanted, held, refused = _wanted(context, request, instant)
    asked = wanted[: min(MAX_PAGES, MAX_CONTENTS_PAGES)]
    result: dict[str, Any] = {
        "knowledge_base": kb_id,
        "source": request.source_name,
        "as_of": instant,
        "dry_run": bool(request.dry_run),
        "asked": len(asked),
        "remaining": len(wanted) - len(asked),
        "already_held": held,
        "refused": refused,
        "stored": [],
        "missing": [],
        "estimate_dollars": round(estimate_micros(CONTENTS, len(asked)) / 1_000_000, 6),
        "cost_dollars": 0.0,
    }
    if request.dry_run or not asked:
        return result
    client = _client(context, kb_id, len(asked))
    from pheasant.web.exa import ExaError

    try:
        answer = client.contents([str(row["path"]) for row in asked], as_of=instant)
    except ExaError as exc:
        raise PastPagesUnavailable(str(exc)) from exc
    result["cost_dollars"] = round((answer.cost_micros or 0) / 1_000_000, 6)
    pages = {page.url: page for page in answer.pages}
    keeper = _Keeper(context, kb_id, request.source_name, instant)
    for row in asked:
        url = str(row["path"])
        page = pages.get(url)
        if page is None:
            result["missing"].append({"url": url, "reason": answer.missing.get(url, "not held")})
            continue
        stored, reason = keeper.keep(row, page)
        entry = {"path": row["relative_path"], "url": url}
        if stored:
            result["stored"].append({**entry, "from": instant, "to": row["since"]})
        else:
            result["refused"].append({**entry, "reason": reason})
    return result


def fillable(connector: Any, url: Any, relative_path: Any) -> bool:
    if not str(url or "").startswith(("http://", "https://")):
        return False
    return bool(connector is not None and connector.is_public_page(str(relative_path or "")))


def connector_of(context: ServiceContext, source_name: str) -> Any:
    from pheasant.services.source_urls import _source
    from pheasant.sync.connectors import SourceConnector, connector_for_source

    try:
        connector = connector_for_source(_source(context, source_name), context.state)
    except Exception:  # noqa: BLE001 - a source with no usable connector holds no public page
        return None
    return connector if isinstance(connector, SourceConnector) else None


def _client(context: ServiceContext, kb_id: str, count: int) -> Any:
    from pheasant.services import search_providers
    from pheasant.services.workspaces import workspace_of_kb
    from pheasant.telemetry.usage import workspace_token
    from pheasant.web.exa import CONTENTS

    workspace = workspace_of_kb(context, kb_id)
    with workspace_scope.bind(workspace):
        settings = search_providers.workspace_settings(context, kb_id)
    client = search_providers.client_for(context, kb_id, workspace, settings, FEATURE, None)
    if client is None:
        raise search_providers.ExaNotConnected(settings.exa_connection)
    capped = search_providers._guard(context, kb_id, workspace_token(workspace), settings)
    reason = capped(CONTENTS, count)
    if reason:
        raise PastPagesUnavailable(reason)
    return client


def _wanted(
    context: ServiceContext, request: PastPagesRequest, instant: str
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    from pheasant.services.inventory import reader

    params: list[Any] = [request.source_name]
    named = ""
    if request.documents is not None:
        if not request.documents:
            raise InvalidRequest("documents must name at least one page, or be left out")
        named = " AND (a.relative_path = ANY(?::text[]) OR a.path = ANY(?::text[]))"
        params += [list(request.documents), list(request.documents)]
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT a.id, a.source_id, a.type, a.path, a.relative_path, a.mime_type, a.acl, "
            "least(coalesce(a.version_from, a.last_indexed_at), (SELECT min(v.valid_from) "
            "FROM document_versions v WHERE v.artifact_id = a.id)) AS since "
            f"FROM artifacts a WHERE a.source_id=?{named} AND a.path LIKE 'http%' "
            "ORDER BY a.relative_path",
            tuple(params),
        )
    ]
    connector = connector_of(context, request.source_name)
    rows = [row for row in rows if fillable(connector, row["path"], row["relative_path"])]
    admit = reader(context, request.principal, request.principal_groups)
    if admit is not None:
        rows = admit(rows)
    if request.documents is not None and not rows:
        raise InvalidRequest("none of the documents named is a web page of this source")
    if not rows:
        raise InvalidRequest(f"{request.source_name} holds no web pages")
    held = [row for row in rows if str(row["since"] or "") <= instant]
    refused, wanted = [], []
    denied = corpus_policy.denylist_of(context.config)
    for row in rows:
        if str(row["since"] or "") <= instant:
            continue
        problem = _unsendable(str(row["path"]))
        if problem is None and corpus_policy.denied_by(str(row["relative_path"]), denied):
            problem = "this page is on the corpus denylist"
        if problem:
            refused.append({"path": row["relative_path"], "url": row["path"], "reason": problem})
        else:
            wanted.append(row)
    return wanted, len(held), refused


PRIVATE_SUFFIXES = (".local", ".internal", ".corp", ".lan", ".intranet", ".home", ".localhost")


def _unsendable(url: str) -> str | None:
    from urllib.parse import urlsplit

    from pheasant.security import egress
    from pheasant.security.url_policy import UrlPolicyError, require_public_urls
    from pheasant.web.exa import CONTENTS_DESTINATION

    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or "." not in host or host.endswith(PRIVATE_SUFFIXES) or parts.username:
        return "not a public web page, so its address is not sent to Exa"
    try:
        require_public_urls([url])
    except UrlPolicyError:
        return "not a public web page, so its address is not sent to Exa"
    decision = egress.check(url, destination=CONTENTS_DESTINATION, public=True)
    if not decision.allowed or decision.held:
        return "its address holds something private, so it is not sent to Exa"
    return None


class _Keeper:
    def __init__(self, context: ServiceContext, kb_id: str, source_name: str, instant: str) -> None:
        from pheasant.services.source_urls import _source
        from pheasant.sync.content_guard_pass import GuardPass

        self.state = context.state
        self.source = _source(context, source_name)
        self.instant = instant
        connector = connector_of(context, source_name)
        self.guard = GuardPass.for_source(
            _Region(context.config, context.state), self.source, connector
        )

    def keep(self, row: dict[str, Any], page: Any) -> tuple[bool, str]:
        from pheasant.ingestion.pipeline import parse_connector_payload
        from pheasant.sync.connectors import ConnectorItem, ConnectorPayload

        content = page.text.encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        item = ConnectorItem(
            identity=str(row["path"]),
            relative_path=str(row["relative_path"]),
            uri=str(row["path"]),
            mime_type="text/plain",
            sha256=digest,
            size_bytes=len(content),
        )
        parsed = parse_connector_payload(
            self.source,
            item,
            ConnectorPayload(
                item=item,
                content=content,
                mime_type="text/plain",
                metadata={"path": str(row["path"])},
                normalized_text=page.text,
            ),
            git_metadata=(None, None, False),
        )
        if parsed is None or not parsed.chunks:
            return False, "the page had no text then"
        scanner = getattr(self.guard, "scanner", None)
        if scanner is not None:
            verdict = scanner.inspect(parsed)
            if verdict.outcome in {"hold", "block"}:
                return False, "the content guard keeps this page out"
            parsed = verdict.parsed
        kept = document_history.add_version(
            self.state,
            {
                "artifact_id": row["id"],
                "source_id": row["source_id"],
                "type": row["type"],
                "path": row["path"],
                "relative_path": row["relative_path"],
                "mime_type": row["mime_type"],
                "size_bytes": len(content),
                "sha256": digest,
                "last_indexed_at": time_travel.now(),
                "status": "indexed",
                "acl": row["acl"] if not isinstance(row["acl"], dict) else json.dumps(row["acl"]),
                "valid_from": self.instant,
                "valid_to": row["since"],
                "reason": document_history.EXA_SNAPSHOT,
            },
            [
                {
                    "id": (
                        f"chunk:{row['source_id']}:{row['relative_path']}:"
                        f"sha256={chunk.text_hash}:chunk={chunk.index:04d}"
                    ),
                    "artifact_id": row["id"],
                    "source_id": row["source_id"],
                    "chunk_index": chunk.index,
                    "heading_path": chunk.heading_path,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "text": chunk.text,
                    "text_hash": chunk.text_hash,
                    "summary": chunk.text[:240],
                    "token_estimate": chunk.token_estimate,
                    "page_start": None,
                    "page_end": None,
                }
                for chunk in parsed.chunks
            ],
        )
        return kept, "" if kept else "this date is already held"


@dataclass(frozen=True)
class _Region:
    config: Any
    state: Any
