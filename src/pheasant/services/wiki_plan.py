from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.graph.boilerplate import is_furniture_entity
from pheasant.graph.entity_registry import best_label, name_key
from pheasant.persistence import wiki_tables as tables
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.artifact_scope import is_artifacts_source
from pheasant.services.wiki_store import slug_for

ENTITY, TYPE, TOPIC = "entity", "type", "topic"
MAX_LABELS = 1500
ASKED_DAYS = 90
ASKED_ROWS = 2000
ASKED_WEIGHT = 3
OPEN = (
    "(a.acl IS NULL OR a.acl IN ('', 'null', '{}') "
    "OR COALESCE((a.acl::jsonb ->> 'public')::boolean, FALSE))"
)


@dataclass(frozen=True)
class Subject:
    subject: str
    title: str
    slug: str
    kind: str
    documents: int
    asked: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "title": self.title,
            "slug": self.slug,
            "kind": self.kind,
            "documents": self.documents,
        }


def is_private(context: ServiceContext) -> bool:
    row = kb_scope.lifecycle_row(context.state, context.knowledge_base()) or {}
    return row.get("visibility") == "private"


def open_documents(context: ServiceContext) -> str:
    return OPEN if is_private(context) else f"{OPEN} AND a.private_owner IS NULL"


def sources(context: ServiceContext) -> list[str]:
    kb_id, configured = context.knowledge_base(), context.config.knowledge_base_id
    return [
        name
        for name in kb_scope.sources_of(context.state, kb_id, configured)
        if not is_artifacts_source(name) and not name.startswith("__")
    ]


def _mentions(context: ServiceContext, names: list[str]) -> list[Any]:
    return context.state.rows(
        "SELECT n.label, n.type, COUNT(DISTINCT a.id) AS documents FROM artifacts a "
        "JOIN graph_edges e ON e.source=a.id AND e.kb_id=? "
        "JOIN graph_nodes n ON n.kb_id=e.kb_id AND n.node_id=e.target "
        f"WHERE a.source_id = ANY(?::text[]) AND {open_documents(context)} "
        "AND ((n.type='entity' AND e.type='mentions') OR n.type='okf_type') "
        "GROUP BY n.label, n.type "
        "ORDER BY COUNT(DISTINCT a.id) DESC, lower(n.label) LIMIT ?",
        (context.config.knowledge_base_id, names, MAX_LABELS),
    )


def _headings(context: ServiceContext, names: list[str], least: int) -> list[Any]:
    return context.state.rows(
        "SELECT MIN(leaf) AS label, COUNT(DISTINCT id) AS documents FROM ("
        "SELECT a.id, trim(regexp_replace(c.heading_path, '^.*[>›/]', '')) AS leaf "
        "FROM artifacts a JOIN chunks c ON c.artifact_id=a.id "
        f"WHERE a.source_id = ANY(?::text[]) AND {open_documents(context)} "
        "AND COALESCE(c.heading_path, '') <> '') h "
        "WHERE length(leaf) BETWEEN 4 AND 60 GROUP BY lower(leaf) "
        "HAVING COUNT(DISTINCT id) >= ? ORDER BY COUNT(DISTINCT id) DESC, lower(leaf) LIMIT 300",
        (names, least),
    )


def _questions(context: ServiceContext) -> list[str]:
    since = (datetime.now(UTC) - timedelta(days=ASKED_DAYS)).isoformat()
    rows = context.state.rows(
        "SELECT DISTINCT query_text FROM interaction_events WHERE kb_id=? AND started_at>=? "
        "AND query_text IS NOT NULL AND query_text<>'' LIMIT ?",
        (context.knowledge_base(), since, ASKED_ROWS),
    )
    return [f" {re.sub(r'[^a-z0-9]+', ' ', str(r['query_text']).lower())} " for r in rows]


_COMMON = frozenset(
    "overview introduction summary example examples usage notes contents references background "
    "conclusion faq installation install setup getting started changelog license authors links "
    "related resources appendix note see also about readme todo".split()
)


def _worth(label: str) -> bool:
    words = re.findall(r"[\w'-]+", label.lower())
    return (
        2 < len(label) <= 60
        and bool(words)
        and not set(words) <= _COMMON
        and not label.replace(" ", "").isdigit()
        and not is_furniture_entity(label)
    )


def subjects(context: ServiceContext, least: int, plan: dict[str, Any]) -> list[Subject]:
    from pheasant.extensions import wiki_subjects

    names = sources(context)
    if not names:
        return []
    merged: dict[tuple[str, str], dict[str, Any]] = {}

    def add(label: str, kind: str, documents: int) -> None:
        label = " ".join(label.split())
        if not _worth(label):
            return
        key = (TYPE if kind == TYPE else "", name_key(label) or label.lower())
        held = merged.setdefault(key, {"labels": [], "kind": kind, "documents": 0})
        held["labels"].append(label)
        held["documents"] = max(held["documents"], documents)

    for row in _mentions(context, names):
        add(
            str(row["label"] or ""), TYPE if row["type"] == "okf_type" else ENTITY, row["documents"]
        )
    for row in _headings(context, names, least):
        add(str(row["label"] or ""), TOPIC, int(row["documents"]))
    pinned = {name_key(p) or p.lower(): p for p in plan.get("pinned") or []}
    dropped = {name_key(d) or d.lower() for d in plan.get("dropped") or []}
    others = wiki_subjects(context.state, context.knowledge_base())
    theirs = {name_key(name) or name.lower() for name in others}
    questions = _questions(context)
    found: list[Subject] = []
    taken: Counter[str] = Counter()
    for (_group, key), held in merged.items():
        if key in dropped or key in theirs:
            continue
        title = pinned.pop(key, None) or best_label(held["labels"]) or held["labels"][0]
        words = f" {re.sub(r'[^a-z0-9]+', ' ', title.lower()).strip()} "
        asked = sum(1 for question in questions if words in question) if len(words) > 4 else 0
        if held["documents"] < least and title not in (plan.get("pinned") or []):
            continue
        slug = slug_for(context, title)
        taken[slug] += 1
        if taken[slug] > 1:
            slug = f"{slug}-{taken[slug]}"
        found.append(Subject(key, title, slug, held["kind"], int(held["documents"]), asked))
    for key, title in pinned.items():
        found.append(Subject(key, title, slug_for(context, title), TOPIC, 0))
    first = {name_key(p) or p.lower() for p in plan.get("pinned") or []}
    return sorted(
        found,
        key=lambda one: (
            one.subject not in first,
            -(one.documents + ASKED_WEIGHT * one.asked),
            one.title.lower(),
        ),
    )


def missing(context: ServiceContext, least: int, most: int, plan: dict[str, Any]) -> list[Subject]:
    held = tables.pages(context.state, context.knowledge_base())
    settled = {page["subject"] for page in held if page["state"] != tables.RETIRED}
    room = most - sum(1 for page in held if page["state"] in (tables.PUBLISHED, tables.HELD))
    waiting = [one for one in subjects(context, least, plan) if one.subject not in settled]
    known = {page["slug"]: page["subject"] for page in held}
    out = []
    for one in waiting:
        if known.get(one.slug, one.subject) != one.subject:
            continue
        out.append(one)
    return out[: max(0, room)]
