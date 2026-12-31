from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from typing import Any

from pheasant.extensions import (
    PageGroup,
    PageItem,
    PageKind,
    PageOffer,
    PageTab,
    installed_extensions,
)
from pheasant.registry.kb_names import local_name, owner_of, qualify
from pheasant.services import kb_scope

FAILED, PAUSED, HELD, ACTIVE = "failed", "paused", "held", "active"
MOST_NAMED_SOURCES = 25


def _marks(**said: bool) -> frozenset[str]:
    return frozenset(name for name, on in said.items() if on)


def failed(status: Any) -> bool:
    from pheasant.job_snapshots import FAILED_SYNC_STATUSES

    said = str(status or "")
    return said in FAILED_SYNC_STATUSES or "error" in said


def _source_item(context: Any, row: Mapping[str, Any]) -> PageItem:
    settings = json.loads(row["config_json"] or "{}").get("sync") or {}
    broken, paused = failed(row["last_status"]), bool(settings.get("paused"))
    says = "its last read failed" if broken else "it is paused" if paused else ""
    name = str(row["name"])
    marks = _marks(failed=broken, paused=paused, active=not paused)
    return PageItem(local_name(name), {"source": local_name(name)}, says, (name,), "", marks)


def _source(context: Any, kb_id: str, named: str) -> PageItem | None:
    configured = context.config.knowledge_base_id
    name = qualify(kb_id, named, configured)
    row = context.state.get_source(name)
    if row is None or name.startswith("__") or owner_of(name, configured) != kb_id:
        return None
    return _source_item(context, row)


def _failed_sources(context: Any, kb_id: str) -> Iterable[PageItem]:
    names = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    rows = [context.state.get_source(name) for name in names if not name.startswith("__")]
    return [_source_item(context, row) for row in rows if row and failed(row["last_status"])]


def _document(context: Any, kb_id: str, named: str) -> PageItem | None:
    from pheasant.services import scope

    rows = kb_scope.visible_rows(
        context, kb_id, [dict(one) for one in scope.named(context, named)], key="source_id"
    )
    exact = [
        one
        for one in rows
        if named in (one["id"], f"{one['source_id']}/{one['relative_path']}")
        or named == f"{local_name(one['source_id'])}/{one['relative_path']}"
    ]
    if len(exact) != 1:
        return None
    source, path = str(exact[0]["source_id"]), str(exact[0]["relative_path"])
    values = {"document": path, "documents": f"{source}/{path}", "source": local_name(source)}
    return PageItem(path.rpartition("/")[2] or path, values, "", (source,), path)


def _knowledge_base(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.services import manage_hear

    held = next((one for one in manage_hear._bases(context) if one["id"] == named), None)
    return PageItem(str(held["name"]), {"kb": held["id"]}) if held else None


def _node(context: Any, kb_id: str, named: str) -> PageItem | None:
    from pheasant.services import graph

    if named.startswith("file:"):
        return _document(context, kb_id, named.split("#")[0])
    attrs = context.graph.nodes.get(named)
    if attrs is None:
        return None
    node = dict(attrs)
    if source := str(node.get("source_id") or ""):
        if owner_of(source, context.config.knowledge_base_id) != kb_id:
            return None
    if artifact := node.get("artifact_id"):
        graph.require_readable(context, str(artifact), None)
    graph._admit_private(context.state, {"node": node}, named)
    says = f"a {node.get('type')} in the graph" if node.get("type") else "a node in the graph"
    return PageItem(str(node.get("label") or named), {}, says, (source,) if source else ())


def _wiki_page(context: Any, _kb: str, slug: str) -> PageItem | None:
    from pheasant.services import wiki

    held = next((one for one in wiki.index(context)["pages"] if one["slug"] == slug), None)
    if held is None:
        return next((one for one in _held_pages(context, _kb) if one.values["page"] == slug), None)
    waits = held.get("state") == HELD
    return PageItem(
        str(held["title"]),
        {"page": slug, "pages": slug, "subject": str(held["title"])},
        "a new version waits for a decision" if waits else "",
        _cited(wiki.read(context, slug)) if not waits else (),
        marks=_marks(held=waits),
    )


def _cited(page: Mapping[str, Any]) -> tuple[str, ...]:
    found = (str(one["source"]) for one in page.get("sources") or () if one.get("source"))
    return tuple(dict.fromkeys(found))[:MOST_NAMED_SOURCES]


def _held_pages(context: Any, _kb: str) -> Iterable[PageItem]:
    from pheasant.services import wiki

    return [
        PageItem(
            str(one["title"]),
            {"page": one["slug"], "pages": one["slug"], "subject": str(one["title"])},
            "a new version waits for a decision",
            marks=_marks(held=True),
        )
        for one in wiki.held(context)["held"]
    ]


def _report(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.services import artifacts

    held = artifacts._load(context, named)
    archived = bool(held.get("archived_at"))
    marks = _marks(archived=archived, active=not archived)
    return PageItem(str(held["title"]), {"titles": named}, marks=marks)


def _finding(context: Any, kb_id: str, named: str) -> PageItem | None:
    from pheasant.services import findings

    held = findings.get(context, named, knowledge_base=kb_id)
    return PageItem(str(held["text"]), {"finding": named}, f"a finding, {held['state']}")


def _watch(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.services import watches

    held = watches.get_watch(context, named, None)
    paused = held["state"] == PAUSED
    return PageItem(
        str(held["title"] or held["question"]),
        {"watch": named},
        f"a watch, {held['state']}",
        tuple(str(one) for one in held.get("sources") or ())[:MOST_NAMED_SOURCES],
        marks=_marks(paused=paused, active=not paused),
    )


def _task(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.services import schedules

    held = schedules.get(context, named)
    state = str(held["state"])
    marks = _marks(paused=state == PAUSED, active=state == ACTIVE)
    return PageItem(str(held["task"]), {"task": named}, f"a scheduled task, {state}", marks=marks)


def _gap(context: Any, kb_id: str, named: str) -> PageItem | None:
    from pheasant.services import gaps

    held = gaps.describe_gap(context, named, kb_id)
    said = held.get("question") or held.get("title") or named
    return PageItem(str(said), {"gap": named}, "a question nobody could answer")


def _setting(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.security.authorization import require_permission
    from pheasant.services import admin_settings, setting_catalog

    require_permission(setting_catalog.SETTINGS_MANAGE)
    held = next((one for one in admin_settings.everything(context) if one["name"] == named), None)
    return PageItem(str(held["label"]), {"setting": named}, "a setting") if held else None


def _section(_context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.security.authorization import allowed
    from pheasant.services import setting_catalog

    for area, _label, _says in setting_catalog.AREAS:
        for page in setting_catalog.pages_of(area):
            if page.id == named and allowed(page.needs):
                return PageItem(page.label, {}, "a section of Admin")
    return None


def _run(right: str, key: str, says: str, listed: str) -> Callable[..., PageItem | None]:
    def find(context: Any, kb_id: str, named: str) -> PageItem | None:
        from pheasant.evaluation import store as evaluation
        from pheasant.security.authorization import require_permission
        from pheasant.tuning import store as tuning

        require_permission(right)
        module = tuning if listed == "list_experiments" else evaluation
        rows = getattr(module, listed)(context.state, kb_id, limit=200)
        found = any(str(one.get("experiment_id") or one.get("run_id")) == named for one in rows)
        return PageItem(named, {key: named}, says) if found else None

    return find


def _job(context: Any, _kb: str, named: str) -> PageItem | None:
    from pheasant.services import agent_health

    held = agent_health._job(context, _kb, named)["_settled"]
    return PageItem(str(held["job"]), {"job": named}, "a job") if held["id"] == named else None


def _act(label: str, do: str, key: str, kind: str, mark: str = "", **more: Any) -> PageOffer:
    return PageOffer(label, steps=({"do": do, key: f"{{{kind}}}", **more},), mark=mark)


ASK_SOURCE = PageOffer("What is in it?", "Summarize what {name} covers, in five points")

SOURCES = PageTab(
    "sources",
    "Sources",
    ("Sources", "Pages, pictures and video", "Documents", "Content guard"),
    (
        PageKind(
            "source",
            "Source",
            "source",
            _source,
            (
                _act("Read it again", "sync_source", "source", "source"),
                _act("Go on reading it", "resume_source", "source", "source", PAUSED),
                ASK_SOURCE,
                _act("Pause it", "pause_source", "source", "source", ACTIVE),
            ),
        ),
        PageKind(
            "document",
            "Document",
            "document",
            _document,
            (
                PageOffer("Sum it up", "Summarize {name} in five points"),
                PageOffer("What depends on it?", "Which other documents rely on {name}?"),
            ),
            ("documents",),
        ),
    ),
    (PageGroup("failed_sources", "every source that failed", "source", _failed_sources),),
    (
        _act("Read what failed again", "sync_source", "source", "failed_sources"),
        PageOffer("What failed, and why?", "Which sources failed to sync, and why?"),
        PageOffer("Least used sources", "Never used sources"),
        PageOffer("Add a source", begin="Add https://"),
    ),
)

TABS = (
    PageTab(
        "ask",
        "Ask",
        ("Sources", "Knowledge bases", "Saved work", "Schedules"),
        offers=(
            PageOffer("What is ready?", "What's ready?"),
            PageOffer("Most used sources", "Most used sources"),
            PageOffer("Add a source", begin="Add https://"),
        ),
    ),
    SOURCES,
    PageTab(
        "graph",
        "Graph",
        ("Knowledge bases", "Sources", "Combined"),
        (
            PageKind(
                "node",
                "Node",
                "node",
                _node,
                (
                    PageOffer("What is it?", "What is {name}, and what is it connected to?"),
                    PageOffer("Where is it used?", "Which documents mention {name}?"),
                ),
            ),
        ),
        offers=(
            PageOffer("What is in here?", "What are the main subjects in this knowledge base?"),
            PageOffer("Add a source", begin="Add https://"),
        ),
    ),
    PageTab(
        "builder",
        "Builder",
        ("Knowledge bases", "Combined", "Packs", "Sources"),
        (
            PageKind(
                "knowledge_base",
                "Knowledge base",
                "kb",
                _knowledge_base,
                (
                    PageOffer("What is in it?", "What is in {name}?"),
                    PageOffer("Describe it", begin="Describe {name} as "),
                    PageOffer("Add a source", begin="Add https:// to {name}"),
                ),
            ),
        ),
        offers=(
            PageOffer("Make a new one", begin="Create a knowledge base called "),
            PageOffer("Combine some", begin="Combine "),
        ),
    ),
    PageTab(
        "workspace",
        "Knowledge bases",
        ("Knowledge bases", "Combined", "Packs", "Access", "Shared with other companies"),
        offers=(
            PageOffer("What do I have?", "Show my knowledge bases"),
            PageOffer("Make a new one", begin="Create a knowledge base called "),
        ),
    ),
    PageTab(
        "wiki",
        "Wiki",
        ("Wiki", "Knowledge bases"),
        (
            PageKind(
                "wiki_page",
                "Wiki page",
                "page",
                _wiki_page,
                (
                    _act("Publish the new version", "wiki.publish", "page", "wiki_page", HELD),
                    _act("Turn it down", "wiki.turn_down", "page", "wiki_page", HELD),
                    PageOffer("What changed?", "What changed on {name} lately, and why?"),
                    _act("Always keep it", "wiki.pin", "subject", "wiki_page"),
                    PageOffer("Change a sentence", begin="On this page, change "),
                ),
                ("pages", "subject"),
            ),
        ),
        (PageGroup("held_pages", "every held change", "wiki_page", _held_pages),),
        (
            PageOffer(
                "Publish what waits", steps=({"do": "wiki.publish", "page": "{held_pages}"},)
            ),
            PageOffer("Keep a page on", begin="Keep a wiki page on "),
        ),
    ),
    PageTab(
        "artifacts",
        "Artifacts",
        ("Saved work", "What it learned"),
        (
            PageKind(
                "report",
                "Saved report",
                "titles",
                _report,
                (
                    PageOffer("Sum it up", "Summarize the saved report {name}"),
                    _act("Put it away", "saved.put_away", "titles", "report", ACTIVE),
                    _act("Bring it back", "saved.bring_back", "titles", "report", "archived"),
                    PageOffer("Write another", begin="Draft a two page brief on "),
                ),
            ),
            PageKind(
                "finding",
                "Finding",
                "finding",
                _finding,
                (
                    _act("Confirm it", "findings.decide", "finding", "finding", decision="confirm"),
                    PageOffer("Turn it down", begin="Turn down this finding because "),
                    PageOffer("Is it still right?", "Is this still right: {name}"),
                ),
            ),
        ),
        offers=(
            PageOffer("What waits for me?", "Findings"),
            PageOffer("Write a report", begin="Draft a two page brief on "),
        ),
    ),
    PageTab(
        "watches",
        "Watches",
        ("Watches", "Schedules"),
        (
            PageKind(
                "watch",
                "Watch",
                "watch",
                _watch,
                (
                    PageOffer("What changed?", "What changed about this: {name}"),
                    _act("Pause it", "watches.pause", "watch", "watch", ACTIVE),
                    _act("Go on watching", "watches.resume", "watch", "watch", PAUSED),
                    _act("Stop watching", "watches.stop", "watch", "watch"),
                ),
            ),
        ),
        offers=(
            PageOffer("What is ready?", "What's ready?"),
            PageOffer("Watch something", begin="Watch what "),
        ),
    ),
    PageTab(
        "schedules",
        "Scheduled",
        ("Schedules", "Watches"),
        (
            PageKind(
                "task",
                "Scheduled task",
                "task",
                _task,
                (
                    _act("Run it now", "schedules.run", "task", "task"),
                    _act("Pause it", "schedules.pause", "task", "task", ACTIVE),
                    _act("Go on with it", "schedules.resume", "task", "task", PAUSED),
                    PageOffer("Latest results", "Latest results"),
                ),
            ),
        ),
        offers=(
            PageOffer("Latest results", "Latest results"),
            PageOffer("Plan something", begin="Every weekday at 8, "),
        ),
    ),
    PageTab(
        "gaps",
        "Knowledge gaps",
        ("What it learned", "Sources"),
        (
            PageKind(
                "gap",
                "Knowledge gap",
                "gap",
                _gap,
                (
                    PageOffer("Try it again", "{name}"),
                    PageOffer("Find pages for it", begin="Search the internet for pages on "),
                    PageOffer("Give it to someone", begin="Assign this gap to "),
                ),
            ),
        ),
        offers=(
            PageOffer("What is asked most?", "What could nobody answer this month?"),
            PageOffer("Add a source", begin="Add https://"),
        ),
    ),
    PageTab(
        "quality",
        "Quality",
        ("Search quality", "Health"),
        (
            PageKind(
                "measurement",
                "Measurement",
                "run",
                _run("knowledge.use", "run", "a measurement of search quality", "list_runs"),
            ),
        ),
        offers=(
            PageOffer("Measure it now", steps=({"do": "quality.measure"},)),
            PageOffer("How is it doing?", "How good are the answers lately?"),
        ),
    ),
    PageTab(
        "tuning",
        "Tuning",
        ("Search quality", "Settings"),
        (
            PageKind(
                "tuning_run",
                "Tuning run",
                "experiment",
                _run("tuning.manage", "experiment", "a tuning run", "list_experiments"),
            ),
        ),
        offers=(
            PageOffer("Tune search", steps=({"do": "quality.tune"},)),
            PageOffer(
                "Go back a step",
                steps=({"do": "quality.earlier_settings", "to": "previous"},),
            ),
        ),
    ),
    PageTab(
        "activity",
        "Activity",
        ("Activity", "Sources", "Health"),
        (PageKind("job", "Job", "job", _job, (_act("Clear it", "jobs.clear", "job", "job"),)),),
        offers=(
            PageOffer("What is running?", "Which syncs are running, and what failed today?"),
            PageOffer("Clear what finished", steps=({"do": "jobs.clear_finished"},)),
        ),
    ),
    PageTab(
        "admin",
        "Admin",
        ("Settings", "Access", "Models", "Health", "Content guard", "Schedules"),
        (
            PageKind(
                "setting",
                "Setting",
                "setting",
                _setting,
                (
                    PageOffer("What does it do?", "What does the setting {name} do?"),
                    PageOffer("Change it", begin="Set {name} to "),
                ),
            ),
            PageKind("section", "Admin section", "section", _section),
        ),
        offers=(
            PageOffer("What does it cost?", "What did the agent cost this week?"),
            PageOffer("Give someone access", begin="Make "),
        ),
    ),
)


@cache
def tabs() -> dict[str, PageTab]:
    added = (tab for extension in installed_extensions() for tab in extension.page_tabs)
    found: dict[str, PageTab] = {}
    for tab in (*TABS, *added):
        if tab.name in found:
            raise RuntimeError(f"Two tabs describe themselves as {tab.name}")
        found[tab.name] = tab
    return found


@cache
def kinds() -> dict[str, PageKind]:
    return {kind.name: kind for tab in tabs().values() for kind in tab.kinds}


def touched(action: Mapping[str, Any]) -> list[dict[str, str]]:
    found: dict[tuple[str, str], None] = {}
    for kind in kinds().values():
        for key in (kind.key, *kind.also, *(("knowledge_base",) if kind.key == "kb" else ())):
            value = action.get(key)
            for one in value if isinstance(value, (list, tuple)) else (value,):
                if isinstance(one, str) and one:
                    named = local_name(one) if key == "source" else one
                    found[(kind.name, named)] = None
    return [{"kind": kind, "id": named} for kind, named in found][:MOST_NAMED_SOURCES]


@cache
def groups() -> dict[str, PageGroup]:
    return {group.name: group for tab in tabs().values() for group in tab.groups}
