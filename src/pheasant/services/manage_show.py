from __future__ import annotations

from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import allowed
from pheasant.services import ServiceContext
from pheasant.services import manage_talk as talk


def show(context: ServiceContext, heard: talk.Heard) -> list[dict[str, Any]]:
    if heard.managed.do == words.KBS:
        return _show_bases(context)
    if heard.managed.do == words.USED:
        return _show_usage(context, heard.managed.values)
    return _show_base(context, str((heard.action or {})["knowledge_base"]))


def _facts(title: str, rows: list[tuple[str, str]]) -> dict[str, Any]:
    shown = [{"label": label, "value": value} for label, value in rows]
    return {"type": "facts", "title": title, "rows": shown}


def _show_bases(context: ServiceContext) -> list[dict[str, Any]]:
    bases = talk._bases(context)
    rows = []
    for kb in bases:
        state = "" if kb["lifecycle"] == "active" else f", {kb['lifecycle'].replace('_', ' ')}"
        rows.append((kb["name"], f"{talk._held(kb)}{state}"))
    parts = [_facts("Your knowledge bases", rows)]
    if allowed(talk.WRITE):
        options = [{"label": said, "say": said} for said in talk.EXAMPLES[:1]]
        parts.append({"type": "choices", "options": options})
    return parts


def _show_base(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    kb = talk._named(context, kb_id)
    names = [local_name(name) for name in talk._sources(context, kb_id)]
    more = f" and {len(names) - talk.MOST_NAMED} more" if len(names) > talk.MOST_NAMED else ""
    rows = [
        ("Holds", talk._held(kb)),
        ("Sources", (", ".join(names[: talk.MOST_NAMED]) or "None yet") + more),
        ("Who can open it", talk._WHO.get(str(kb["visibility"]), str(kb["visibility"]))),
        ("Owner", kb["owner"] or "The people who run this install"),
        ("Kept", kb["expires_at"] or "Until you remove it"),
    ]
    if kb["description"]:
        rows.insert(0, ("About", kb["description"]))
    return [_facts(kb["name"], rows)]


def _day(stamp: str | None) -> str:
    return f", last {stamp[:10]}" if stamp else ""


def _show_usage(context: ServiceContext, asked: dict[str, Any]) -> list[dict[str, Any]]:
    from pheasant.services import document_uses

    sort = str(asked.get("sort") or "most").lower()
    source = asked.get("source")
    documents = bool(source) or str(asked.get("what") or "sources").lower() != "sources"
    if documents and not source:
        text = "Say which source, for example: *most used documents in handbook*."
        return [{"type": "text", "text": text, "tone": "plain"}]
    found = document_uses.usage(
        context,
        document_uses.UseQuery(
            source_name=source, sort="cited" if sort == "most" else "unused", limit=talk.MOST_NAMED
        ),
    )
    rows = found["documents" if source else "sources"]
    if sort in {"never", "not"}:
        rows = [row for row in rows if not row["cited"] and not row["found"]]
    total = found["total"]
    title = f"{local_name(source) if source else 'Your sources'}, last {found['days']} days"
    if not rows:
        return [{"type": "text", "text": f"None. Every one was used ({title}).", "tone": "plain"}]
    shown = [
        (
            local_name(row["name"]),
            f"used in {row['cited']} answers, found by {row['found']} searches"
            f"{_day(row['last_used_at'])}",
        )
        for row in rows[: talk.MOST_NAMED]
    ]
    whole = (
        "Together",
        f"used {total['cited']} times, found {total['found']}, opened {total['opened']}",
    )
    link = {"type": "link", "label": "See all usage", "to": "/sources?view=usage"}
    return [_facts(title, [whole, *shown]), link]
