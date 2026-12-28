from __future__ import annotations

import re
from datetime import UTC, datetime

from pheasant.registry.kb_names import SEP, invalidate
from pheasant.services import ServiceContext, audit
from pheasant.services.errors import InvalidRequest, KnowledgeBaseExists

LONGEST = 80


def slug(name: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return text[:48].strip("-")


def checked(context: ServiceContext, kb_id: str, name: str | None) -> str | None:
    if name is None:
        return None
    name = " ".join(name.split())
    if not name or len(name) > LONGEST or SEP in name:
        raise InvalidRequest(f"a name has 1 to {LONGEST} characters and no {SEP!r}")
    taken = context.state.rows(
        "SELECT id FROM knowledge_bases WHERE id<>? AND (id=? OR lower(name)=lower(?))",
        (kb_id, slug(name), name),
    )
    if taken or name.lower() == context.config.knowledge_base_name.lower():
        raise KnowledgeBaseExists(name)
    return name


def rename(context: ServiceContext, kb_id: str, name: str) -> None:
    context.state.execute(
        "UPDATE knowledge_bases SET name=?, updated_at=? WHERE id=?",
        (name, datetime.now(UTC).isoformat(), kb_id),
    )
    invalidate()
    audit.record(
        context.state,
        "knowledge_base.renamed",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"name": name},
    )
