from __future__ import annotations

from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import allowed
from pheasant.services import ServiceContext, agent_scope, agent_sessions, manage_hear, virtual_kbs
from pheasant.services import manage_talk as talk


def show(
    context: ServiceContext, heard: manage_hear.Heard, scope: agent_scope.Scope
) -> list[dict[str, Any]]:
    if heard.managed.do == words.KBS:
        return _show_bases(context)
    if heard.managed.do == words.USED:
        return _show_usage(context, heard.managed.values, scope)
    if heard.managed.do == words.SPENT:
        return _show_costs(context, str(heard.managed.values.get("by") or "day"))
    return _show_base(context, str((heard.action or {})["knowledge_base"]))


def _facts(title: str, rows: list[tuple[str, str]]) -> dict[str, Any]:
    shown = [{"label": label, "value": value} for label, value in rows]
    return {"type": "facts", "title": title, "rows": shown}


def _show_bases(context: ServiceContext) -> list[dict[str, Any]]:
    bases = manage_hear._bases(context)
    rows = []
    for kb in bases:
        state = "" if kb["lifecycle"] == "active" else f", {kb['lifecycle'].replace('_', ' ')}"
        rows.append((kb["name"], f"{talk._held(kb)}{state}"))
    parts = [_facts("Your knowledge bases", rows)]
    if allowed("sources.manage"):
        options = [{"label": said, "say": said} for said in talk.EXAMPLES[:1]]
        parts.append({"type": "choices", "options": options})
    return parts


def _show_base(context: ServiceContext, kb_id: str) -> list[dict[str, Any]]:
    kb = talk._named(context, kb_id)
    names = [local_name(name) for name in manage_hear._sources(context, kb_id)]
    more = (
        f" and {len(names) - manage_hear.MOST_NAMED} more"
        if len(names) > manage_hear.MOST_NAMED
        else ""
    )
    if kb["kind"] == virtual_kbs.KIND:
        rows = [
            ("Kind", "Virtual. It copies nothing and follows every change."),
            ("Reads", virtual_kbs.listed(kb["origins"])),
            ("Who can open it", "Only you"),
        ]
        edit = {"type": "link", "label": "Open in Builder", "to": f"/builder?built={kb_id}"}
        return [_facts(kb["name"], rows), edit]
    rows = [
        ("Holds", talk._held(kb)),
        ("Sources", (", ".join(names[: manage_hear.MOST_NAMED]) or "None yet") + more),
        ("Who can open it", talk._WHO.get(str(kb["visibility"]), str(kb["visibility"]))),
        ("Owner", kb["owner"] or "The people who run this install"),
        ("Kept", kb["expires_at"] or "Until you remove it"),
    ]
    if kb["description"]:
        rows.insert(0, ("About", kb["description"]))
    return [_facts(kb["name"], rows)]


def _show_costs(context: ServiceContext, by: str) -> list[dict[str, Any]]:
    by = by.lower() if by.lower() in agent_sessions.PERIODS else "day"
    told = agent_sessions.costs(context, by)
    if not told["rows"]:
        text = f"The agent did nothing for you in the last {told['days']} days."
        return [{"type": "text", "text": text, "tone": "plain"}]
    rows = [
        (f"{by.capitalize()} of {row['starts']}", f"${row['cost']:.4f}, {row['changes']} changes")
        for row in told["rows"][: manage_hear.MOST_NAMED]
    ]
    title = f"What the agent cost you, last {told['days']} days"
    return [_facts(title, [("Together", f"${told['cost']:.4f}"), *rows])]


def _day(stamp: str | None) -> str:
    return f", last {stamp[:10]}" if stamp else ""


def _used(
    context: ServiceContext, scope: agent_scope.Scope, source: str | None, sort: str
) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    from pheasant.services import document_uses

    rows: list[dict[str, Any]] = []
    total = {"cited": 0, "found": 0, "opened": 0}
    if source:
        bases = [talk._owner_of(context, source)]
    else:
        bases = [scope.here] if scope.here else list(scope.bases)
    asked = document_uses.UseQuery(
        source_name=source,
        sort="cited" if sort == "most" else "unused",
        limit=manage_hear.MOST_NAMED,
    )
    days = 0
    for kb_id in agent_scope.each(scope, bases):
        found = document_uses.usage(context, asked)
        days = found["days"]
        total = {key: total[key] + int(found["total"][key]) for key in total}
        said = f"{scope.name(kb_id)}: " if len(bases) > 1 else ""
        rows += [
            {**row, "name": f"{said}{local_name(row['name'])}"}
            for row in found["documents" if source else "sources"]
        ]
    if len(bases) > 1:
        most = sort == "most"
        rows.sort(key=lambda row: (row["cited"], row["found"]), reverse=most)
    return rows, total, days


def _show_usage(
    context: ServiceContext, asked: dict[str, Any], scope: agent_scope.Scope
) -> list[dict[str, Any]]:
    sort = str(asked.get("sort") or "most").lower()
    source = asked.get("source")
    documents = bool(source) or str(asked.get("what") or "sources").lower() != "sources"
    if documents and not source:
        text = "Say which source, for example: *most used documents in handbook*."
        return [{"type": "text", "text": text, "tone": "plain"}]
    rows, total, days = _used(context, scope, source, sort)
    if sort in {"never", "not"}:
        rows = [row for row in rows if not row["cited"] and not row["found"]]
    title = f"{local_name(source) if source else 'Your sources'}, last {days} days"
    if not rows:
        return [{"type": "text", "text": f"None. Every one was used ({title}).", "tone": "plain"}]
    shown = [
        (
            row["name"],
            f"used in {row['cited']} answers, found by {row['found']} searches"
            f"{_day(row['last_used_at'])}",
        )
        for row in rows[: manage_hear.MOST_NAMED]
    ]
    whole = (
        "Together",
        f"used {total['cited']} times, found {total['found']}, opened {total['opened']}",
    )
    facts = _facts(title, [whole, *shown])
    if scope.wide:
        return [facts]
    return [facts, {"type": "link", "label": "See all usage", "to": "/sources?view=usage"}]
