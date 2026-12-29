from __future__ import annotations

from typing import Any

from pheasant.services import ServiceContext, artifacts, wiki
from pheasant.services.errors import ArtifactNotFound, WikiOff, WikiPageNotFound


def loaded(context: ServiceContext, artifact_id: str, principal: str | None) -> dict[str, Any]:
    rows = context.state.rows(
        "SELECT slug FROM wiki_pages WHERE artifact_id=? AND kb_id=?",
        (str(artifact_id), context.knowledge_base()),
    )
    if not rows:
        return artifacts._load(context, artifact_id, principal)
    try:
        page = wiki.read(context, str(rows[0]["slug"]), principal=principal)
    except (WikiOff, WikiPageNotFound) as exc:
        raise ArtifactNotFound(artifact_id) from exc
    return {
        "id": page["id"],
        "kind": "wiki",
        "title": page["title"],
        "owner": None,
        "archived_at": None,
        "payload": {
            "version": page["public_revision"],
            "slug": page["slug"],
            "watch": {"changed_at": page["updated_at"]},
        },
    }
