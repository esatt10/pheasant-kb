from __future__ import annotations

from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services.agent_act import (
    SETTINGS,
    SOURCES,
    USE,
    Values,
    act,
    back,
    choice,
    source,
    text,
)

LIVE, GUARD = "Live sources and agents", "Content guard"


def _live_add(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import live_sources

    done = live_sources.register(
        context,
        name=action["name"],
        endpoint=action["address"],
        kb_id=kb_id,
        description=action.get("description"),
    )
    return f"{done.get('name') or action['name']} is asked with your questions from now on."


def _live_item(which: str, says: str) -> Any:
    def run(context: Any, kb_id: str, action: Values) -> str:
        from pheasant.services import live_sources

        getattr(live_sources, which)(context, action["source"], action["item"], kb_id=kb_id)
        return says

    return run


def _live_test(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import live_sources

    told = live_sources.test(context, action["source"], action.get("query"), kb_id)
    good = told.get("ok", told.get("status") in ("ok", "healthy", None))
    return f"{local_name(action['source'])} {'answered' if good else 'did not answer'}."


def _agent_add(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import a2a_sources

    a2a_sources.add(context, name=action["name"], address=action["address"], knowledge_base=kb_id)
    return f"{action['name']} is added. It is asked once its card is trusted."


def _agent_review(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import a2a_sources

    a2a_sources.review(context, local_name(action["source"]), action["decision"], kb_id)
    said = {"approve": "is trusted", "reject": "is refused", "recheck": "is checked again"}
    return f"{local_name(action['source'])} {said[action['decision']]}."


def _agent_ask(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import a2a_sources

    told = a2a_sources.ask(context, local_name(action["source"]), action["question"], kb_id)
    said = told.get("answer") or told.get("text") or "It gave no answer."
    return f"{local_name(action['source'])} says: {str(said)[:1200]}"


def _agent_remove(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import a2a_sources, archive

    remove = archive._indexing(context).remove_source
    a2a_sources.remove(context, local_name(action["source"]), remove, kb_id)
    return f"{local_name(action['source'])} is no longer asked."


def _publish(on: bool) -> Any:
    def run(context: Any, kb_id: str, action: Values) -> str:
        from pheasant.services import a2a_publish

        if on:
            given = {key: action[key] for key in ("name", "description") if key in action}
            a2a_publish.publish(context, kb_id, **given)
            return f"Other people's agents can ask {kb_id} now, with a key or a sign-in."
        a2a_publish.unpublish(context, kb_id)
        return f"Other people's agents can no longer ask {kb_id}."

    return run


def _finding(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import content_guard

    content_guard.resolve(
        context,
        source_name=action["source"],
        relative_path=action["path"],
        action=action["decision"],
        knowledge_base=kb_id,
        note=action.get("note"),
    )
    said = {"release": "is released", "dismiss": "is left as it is"}[action["decision"]]
    return f"{action['path']} {said}."


def _scan(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import content_guard

    told = content_guard.scan_indexed(
        context, knowledge_base=kb_id, source_name=action.get("source")
    )
    count = told.get("scanned", told.get("documents", 0))
    count = len(count) if isinstance(count, list) else count
    return f"{count} documents are checked for secrets and personal details."


ACTIONS = (
    act(
        "live.add",
        "Ask a live service with every question. A key it needs is entered by the person.",
        "Ask {name} live",
        "Add it",
        _live_add,
        text("name", "a name"),
        text("address", "its address"),
        text("description", "what it knows", needed=False),
        area=LIVE,
        level=4,
        right=SOURCES,
        undo="Remove the source",
        example="Add the live source tickets at https://tickets.example.com/mcp",
        covers=("POST /live-sources", "live_sources"),
        warn="Questions are sent to that address.",
    ),
    act(
        "live.test",
        "Ask a live service one question to see whether it works.",
        "Try {source}",
        "Try it",
        _live_test,
        source(),
        text("query", "what to ask", needed=False),
        area=LIVE,
        level=2,
        right=USE,
        undo="Nothing to undo",
        example="Test the live source tickets",
        covers=("POST /live-sources/{name}/test",),
    ),
    act(
        "live.keep",
        "Keep a result of a live service as a document.",
        "Keep a result of {source}",
        "Keep it",
        _live_item("keep_item", "The result is kept as a document."),
        source(),
        text("item", "the result's id"),
        area=LIVE,
        level=3,
        right=SOURCES,
        undo="Forget it",
        example="Keep that ticket as a document",
        covers=("POST /live-sources/{name}/keep",),
        returns=back("live.forget", "source", "item"),
    ),
    act(
        "live.forget",
        "Stop keeping a result of a live service.",
        "Forget a result of {source}",
        "Forget it",
        _live_item("forget_item", "The result is no longer kept."),
        source(),
        text("item", "the result's id"),
        area=LIVE,
        level=3,
        right=SOURCES,
        undo="Keep it again while the service has it",
        example="Forget that ticket",
        covers=("POST /live-sources/{name}/forget",),
        returns=back("live.keep", "source", "item"),
    ),
    act(
        "agents.add",
        "Add another company's agent to ask. Its card is checked first.",
        "Add the agent {name}",
        "Add it",
        _agent_add,
        text("name", "a name"),
        text("address", "its address"),
        area=LIVE,
        level=4,
        right=SOURCES,
        undo="Remove the agent",
        example="Add the agent at https://partner.example.com",
        covers=("POST /agents", "agents"),
        warn="Questions are sent to that agent once its card is trusted.",
    ),
    act(
        "agents.review",
        "Trust, refuse or check again the card of an added agent.",
        "Decide on {source}",
        "Decide",
        _agent_review,
        source(said="the agent"),
        choice("decision", "approve, reject or recheck", "approve", "reject", "recheck"),
        area=LIVE,
        level=4,
        right=SOURCES,
        undo="Decide again",
        example="Trust the agent partner",
        covers=("POST /agents/{name}/review",),
        schedulable=False,
    ),
    act(
        "agents.ask",
        "Ask one added agent a question.",
        "Ask {source}",
        "Ask it",
        _agent_ask,
        source(said="the agent"),
        text("question", "the question"),
        area=LIVE,
        level=4,
        right=USE,
        undo="No undo: the question has been sent",
        example="Ask partner what their return policy is",
        covers=("POST /agents/{name}/ask",),
        warn="The question leaves pheasant.",
    ),
    act(
        "agents.remove",
        "Stop asking an added agent.",
        "Remove the agent {source}",
        "Remove it",
        _agent_remove,
        source(said="the agent"),
        area=LIVE,
        level=5,
        right=SOURCES,
        undo="No undo: add the agent again",
        example="Remove the agent partner",
        covers=("DELETE /agents/{name}",),
    ),
    act(
        "agents.publish",
        "Let other people's agents ask this knowledge base.",
        "Let agents ask this knowledge base",
        "Publish it",
        _publish(True),
        text("name", "the name they see", needed=False),
        text("description", "what it knows", needed=False),
        area=LIVE,
        level=4,
        right=SOURCES,
        undo="Take it back",
        example="Publish this knowledge base as an agent",
        covers=("PUT /agents/publication",),
        warn="Anyone with a key or a sign-in for it can ask it.",
        returns=back("agents.unpublish"),
    ),
    act(
        "agents.unpublish",
        "Stop other people's agents from asking this knowledge base.",
        "Stop agents from asking this knowledge base",
        "Take it back",
        _publish(False),
        area=LIVE,
        level=4,
        right=SOURCES,
        undo="Publish it again",
        example="Stop publishing this knowledge base as an agent",
        covers=("DELETE /agents/publication",),
        returns=back("agents.publish"),
    ),
    act(
        "guard.decide",
        "Release a document that the content guard holds, or leave it as it is.",
        "Decide on {path}",
        "Decide",
        _finding,
        source(),
        text("path", "the document"),
        choice("decision", "release or dismiss", "release", "dismiss"),
        text("note", "why", needed=False),
        area=GUARD,
        level=4,
        right=SETTINGS,
        undo="No undo: remove the document to hide it again",
        example="Release contacts.csv, those are public",
        covers=("POST /guard/findings/resolve", "resolve_finding"),
        warn="A released document can be read and quoted.",
        schedulable=False,
    ),
    act(
        "guard.scan",
        "Check documents that are already here for secrets and personal details.",
        "Check documents for secrets",
        "Check them",
        _scan,
        source(needed=False),
        area=GUARD,
        level=3,
        right=SETTINGS,
        undo="Nothing to undo",
        example="Check handbook for secrets",
        covers=("POST /guard/scan", "scan_for_sensitive_content"),
    ),
)
