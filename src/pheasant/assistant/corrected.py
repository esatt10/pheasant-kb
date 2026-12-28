from __future__ import annotations

import re
from typing import Any

from pheasant.persistence import corrections, time_travel

ORIGIN = "correction"
MOST = 5
ENOUGH = 0.5
LABEL = "a correction a person gave; it replaces what the other passages say on this point"
RULE = """\
CORRECTIONS: a passage marked as a correction was given by a person after the other passages were \
written. Where it answers the question, use it and cite it, and do not repeat the statement it \
replaces as true."""


def _stems(text: str) -> set[str]:
    from pheasant.artifacts.gaps import stems, tokens

    return stems(tokens(text))


def _about(entry: dict[str, Any]) -> str:
    target = entry.get("target") or {}
    parts = (entry["question"], target.get("label"), entry["correct"], entry["wrong"])
    return " ".join(str(part) for part in parts if part)


def score(entry: dict[str, Any], query: set[str]) -> float:
    shared = query & _stems(_about(entry))
    if not query or (len(shared) < 2 and len(shared) < len(query)):
        return 0.0
    return len(shared) / len(query)


def keys_of(entry: dict[str, Any]) -> set[tuple[str, str]]:
    return {(str(page["source"]), str(page["path"])) for page in entry["documents"]}


def page_of(hit: Any) -> tuple[str, str]:
    if isinstance(hit, dict):
        from pheasant.search.criteria import path_of, source_of

        return source_of(hit), path_of(hit)
    named = (getattr(hit, name, None) for name in ("source_id", "relative_path"))
    source, path = (str(one or "") for one in named)
    return source, path


def matching(
    entries: list[dict[str, Any]],
    query: str,
    hits: list[Any],
    allowed: Any = None,
    limit: int = MOST,
) -> list[dict[str, Any]]:
    live = [entry for entry in entries if entry["state"] == corrections.ACTIVE]
    if not live:
        return []
    pages = {page_of(hit) for hit in hits}
    asked = _stems(query)
    found: list[tuple[float, str, dict[str, Any]]] = []
    unseen: list[tuple[float, dict[str, Any]]] = []
    for entry in live:
        value = score(entry, asked)
        if keys_of(entry) & pages:
            found.append((1.0 + value, entry["since"], entry))
        elif value >= ENOUGH:
            unseen.append((value, entry))
    if unseen:
        held = [entry for _, entry in unseen]
        names = {entry["id"] for entry in (allowed(held) if allowed else held)}
        found += [(value, entry["since"], entry) for value, entry in unseen if entry["id"] in names]
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [entry for _, _, entry in found[:limit]]


def text_of(entry: dict[str, Any]) -> str:
    target = entry.get("target") or {}
    lines = [f"{target['label']}: {entry['correct']}" if target.get("label") else entry["correct"]]
    if entry["wrong"]:
        lines.append(f"This replaces: {entry['wrong']}")
    if entry["question"]:
        lines.append(f"It was given for the question: {entry['question']}")
    if entry["note"]:
        lines.append(f"Note: {entry['note']}")
    return "\n".join(lines)


def brief(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "correct": entry["correct"],
        "wrong": entry["wrong"],
        "label": (entry.get("target") or {}).get("label"),
        "question": entry["question"],
        "by": entry["person"],
        "at": entry["since"],
    }


def hit(entry: dict[str, Any], rank: int) -> dict[str, Any]:
    who = f" by {entry['person']}" if entry["person"] else ""
    return {
        "node_id": f"correction:{entry['id']}",
        "chunk_id": None,
        "title": f"Correction{who}, {str(entry['since'])[:10]}",
        "type": ORIGIN,
        "origin": ORIGIN,
        "score": 1.0 + 1.0 / (1 + rank),
        "summary": LABEL,
        "chunks": [{"text_preview": text_of(entry)}],
        "correction_id": entry["id"],
        "corrected_by": entry["person"],
        "corrected_at": entry["since"],
    }


def citation(item: dict[str, Any]) -> dict[str, Any]:
    kept = ("origin", "correction_id", "corrected_by", "corrected_at")
    return {key: item[key] for key in kept if item.get(key)}


def admitting(state: Any, security: Any, identities: Any) -> Any:
    from pheasant.persistence import private_scope

    guarded = bool(security is not None and security.acl_enforced)
    if not guarded and not private_scope.active(state):
        return None

    def admit(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        pages = sorted({page for entry in entries for page in keys_of(entry)})
        readable: set[tuple[str, str]] = set()
        for source, path in pages:
            rows = state.rows(
                "SELECT acl FROM artifacts WHERE source_id=? AND relative_path=? LIMIT 1",
                (source, path),
            )
            if rows and (not guarded or _allowed(rows[0]["acl"], security, identities)):
                readable.add((source, path))
        return [entry for entry in entries if not entry["documents"] or keys_of(entry) & readable]

    return admit


def _allowed(acl: Any, security: Any, identities: Any) -> bool:
    from pheasant.security.acl import is_allowed

    public = security.default_visibility != "private"
    return is_allowed(acl, identities(), default_public=public)


class Corrected:
    def __init__(self, state: Any, knowledge_base: str, security: Any, identities: Any) -> None:
        self.entries = corrections.entries(state, knowledge_base, time_travel.bound())
        self._admit = admitting(state, security, identities) if self.entries else None

    @classmethod
    def of(cls, retriever: Any) -> Corrected:
        security = getattr(retriever.config, "security", None)
        return cls(retriever.state, retriever.knowledge_base, security, retriever._acl_identities)

    def found(self, retriever: Any, query: str, passages: list[Any]) -> list[dict[str, Any]]:
        narrowed = ("source_name", "source_names", "source_types", "path_prefix", "exclusion")
        scoped = any(getattr(retriever, name, None) for name in narrowed)
        return self.hits(query, passages, scoped)

    def hits(self, query: str, passages: list[Any], scoped: bool) -> list[dict[str, Any]]:
        if not self.entries:
            return []
        entries = self.entries
        if scoped:
            pages = {page_of(passage) for passage in passages}
            entries = [entry for entry in entries if keys_of(entry) & pages]
        found = matching(entries, query, passages, self._admit)
        return [hit(entry, rank) for rank, entry in enumerate(found)]


_PLAIN = re.compile(r"\s+")


def subject_key(question: str | None, target: dict[str, Any] | None, correct: str) -> str:
    if target and target.get("key"):
        return f"target:{target['key']}"
    asked = _PLAIN.sub(" ", (question or "").lower()).strip(" ?.!")
    return f"question:{asked}" if asked else f"text:{_PLAIN.sub(' ', correct.lower()).strip()}"
