from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant.document_assembly import FUNCTION_WORDS
from pheasant.drafts import document as doc
from pheasant.graph.boilerplate import is_furniture_entity
from pheasant.graph.entity_registry import best_label, name_key
from pheasant.persistence import wiki_tables as tables
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.artifact_scope import is_artifacts_source
from pheasant.services.wiki_store import slug_for

ENTITY, TYPE, TOPIC = "entity", "type", "topic"
SHOWN = (tables.PUBLISHED, tables.HELD)
MAX_LABELS = 1500
ASKED_DAYS = 90
ASKED_ROWS = 2000
ASKED_WEIGHT = 3
NAMED_ROWS = 50_000
NAMED_WORDS = 6
STAYS = 1.25
BY_HAND = ("edited", "sentence removed")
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
    named: int = 0

    @property
    def weight(self) -> float:
        about = 1 + self.named + ASKED_WEIGHT * self.asked
        return about * math.log2(1 + self.documents)

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "title": self.title,
            "slug": self.slug,
            "kind": self.kind,
            "documents": self.documents,
        }


@dataclass(frozen=True)
class Place:
    subject: Subject
    page: dict[str, Any] | None = None
    kept: bool = False

    @property
    def standing(self) -> bool:
        return self.page is not None and self.page["state"] in SHOWN

    @property
    def set_aside(self) -> bool:
        return self.page is not None and self.page["state"] == tables.SET_ASIDE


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


def _phrase(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _named(context: ServiceContext, names: list[str]) -> Counter[str]:
    rows = context.state.rows(
        "SELECT a.relative_path AS path FROM artifacts a "
        f"WHERE a.source_id = ANY(?::text[]) AND {open_documents(context)} "
        "ORDER BY a.id LIMIT ?",
        (names, NAMED_ROWS),
    )
    return named_in([str(row["path"] or "") for row in rows])


def named_in(paths: list[str]) -> Counter[str]:
    found: Counter[str] = Counter()
    for path in paths:
        words = _phrase(path.rsplit("/", 1)[-1].rsplit(".", 1)[0]).split()
        found.update(
            {
                " ".join(words[start : start + size])
                for size in range(1, NAMED_WORDS + 1)
                for start in range(len(words) - size + 1)
            }
        )
    return found


_COMMON = frozenset(
    "overview introduction summary example examples usage notes contents references background "
    "conclusion faq installation install setup getting started changelog license authors links "
    "related resources appendix note see also about readme todo news latest article articles "
    "post posts blog copy link share to page slide part section step chapter figure table "
    "abstract test tests http https json html xml yaml css url urls api apis get put patch delete "
    "create update insert select name names type types info error errors property properties app "
    "handler value values string boolean null true false none runtimeerror valueerror "
    "typeerror request requests response responses index result results state january february "
    "march april may june july august september october november december monday tuesday wednesday "
    "thursday friday saturday sunday".split()
)

_LINKING = FUNCTION_WORDS | frozenset(
    "after again against all already also always although another any because before between both "
    "during each either else even ever every few just least less many more most much neither never "
    "no often only other others otherwise own same since some still through too until very while "
    "within yes yet".split()
)

_SITE_MENU = frozenset(
    {
        "business",
        "career",
        "careers",
        "company",
        "contact",
        "contacts",
        "contact form",
        "home",
        "insights",
        "locations",
        "media",
        "menu",
        "press",
        "press release",
        "press releases",
        "service",
        "services",
        "solutions",
        "welcome",
    }
)
_NAMES = frozenset({"WHO"})


def _worth(label: str) -> bool:
    if label in _NAMES:
        return True
    words = [word for word in re.findall(r"[\w'-]+", label.lower()) if word not in _LINKING]
    return (
        2 < len(label) <= 60
        and not label.startswith("_")
        and not all(word.isdigit() or word in _COMMON for word in words)
        and " ".join(words) not in _SITE_MENU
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
    questions, paths = _questions(context), _named(context, names)
    found: list[Subject] = []
    taken: Counter[str] = Counter()
    said_already: set[str] = set()
    for (_group, key), held in merged.items():
        if key in dropped or key in theirs:
            continue
        title = pinned.pop(key, None) or best_label(held["labels"]) or held["labels"][0]
        words = f" {re.sub(r'[^a-z0-9]+', ' ', title.lower()).strip()} "
        asked = sum(1 for question in questions if words in question) if len(words) > 4 else 0
        if held["documents"] < least and title not in (plan.get("pinned") or []):
            continue
        phrase = _phrase(title)
        if phrase and phrase in said_already and title not in (plan.get("pinned") or []):
            continue
        said_already.add(phrase)
        slug = slug_for(context, title)
        taken[slug] += 1
        if taken[slug] > 1:
            slug = f"{slug}-{taken[slug]}"
        said = max(paths[_phrase(label)] for label in (title, *held["labels"]))
        found.append(Subject(key, title, slug, held["kind"], int(held["documents"]), asked, said))
    for key, title in pinned.items():
        found.append(Subject(key, title, slug_for(context, title), TOPIC, 0))
    first = {name_key(p) or p.lower() for p in plan.get("pinned") or []}
    return sorted(
        found,
        key=lambda one: (
            one.subject not in first,
            -one.weight,
            one.title.lower(),
        ),
    )


def _by_hand(context: ServiceContext) -> set[str]:
    rows = context.state.rows(
        "SELECT p.slug, a.payload_json AS payload FROM wiki_pages p JOIN saved_artifacts a "
        "ON a.id=p.artifact_id WHERE p.kb_id=? AND p.state IN (?,?)",
        (context.knowledge_base(), *SHOWN),
    )
    return {str(row["slug"]) for row in rows if _touched(json.loads(row["payload"]))}


def _touched(payload: dict[str, Any]) -> bool:
    return any(entry.get("did") in BY_HAND for entry in payload["wiki"]["log"]) or any(
        unit.get("edited") for _section, unit in doc.sentences(payload["draft"])
    )


def ranked(context: ServiceContext, least: int, plan: dict[str, Any]) -> list[Place]:
    held = tables.pages(context.state, context.knowledge_base())
    about = {page["subject"]: page for page in held}
    slugs = {page["slug"]: page["subject"] for page in held}
    pinned = {name_key(title) or title.lower() for title in plan.get("pinned") or []}
    by_hand, line = _by_hand(context), []
    for one in subjects(context, least, plan):
        same = one.subject if one.subject in about else slugs.get(one.slug, "")
        if same in about and same != one.subject:
            same = same if _phrase(about[same]["title"]) == _phrase(one.title) else ""
        page = about.pop(same, None)
        if page is None and slugs.get(one.slug, one.subject) != one.subject:
            continue
        if page and page["state"] in (tables.SKIPPED, tables.DROPPED, tables.REMOVED):
            continue
        kept = one.subject in pinned or bool(page and page["slug"] in by_hand)
        line.append(Place(one, page, kept))
    for page in about.values():
        if page["state"] in SHOWN:
            lost = Subject(page["subject"], page["title"], page["slug"], page["kind"], 0)
            line.append(Place(lost, page, page["slug"] in by_hand))
    return in_order(line)


def in_order(line: list[Place]) -> list[Place]:
    return sorted(
        line,
        key=lambda one: (
            not one.kept,
            -one.subject.weight * (STAYS if one.standing else 1),
            one.subject.title.lower(),
        ),
    )


def room(line: list[Place], most: int) -> int:
    return max(most, sum(1 for one in line if one.kept))


def missing(line: list[Place], most: int) -> list[Subject]:
    first = line[: room(line, most)]
    return [one.subject for one in first if not one.standing and not one.set_aside]


def outranked(line: list[Place], most: int) -> list[dict[str, Any]]:
    standing = [one for one in line if one.standing]
    topics = [one for one in standing if one.kept or _worth(one.subject.title)]
    out = topics[room(line, most) :] + [one for one in standing if one not in topics]
    return [one.page for one in out if one.page is not None]
