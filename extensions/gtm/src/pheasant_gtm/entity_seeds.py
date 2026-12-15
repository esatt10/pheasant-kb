"""Catalog companies as entity seeds (`pheasant.graph.entity_registry`).

A catalog knows each company by identity: its catalog id, the name it was
registered under and its website. Handed to the core's entity registry, a
mention spelled like the name, or naming the domain, joins the company's one
entry instead of becoming another name-only entity per source.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any


def entity_seeds(state: Any, kb_id: str) -> Iterator[dict[str, Any]]:
    rows = state.rows(
        "SELECT c.company_id, c.settings_json FROM gtm_catalog_companies c"
        " JOIN sources s ON s.id = c.source_id"
        " WHERE s.knowledge_base_id = ? AND c.removed_at IS NULL ORDER BY c.company_id",
        (kb_id,),
    )
    for row in rows:
        try:
            target = (json.loads(row["settings_json"] or "{}") or {}).get("target") or {}
        except (TypeError, ValueError):
            continue
        company = str(target.get("company") or "").strip()
        website = str(target.get("website") or "").strip()
        if not company and not website:
            continue
        yield {
            "id": f"gtm:{row['company_id']}",
            "label": company or website,
            "names": [company] if company else [],
            "domains": [website] if website else [],
        }
