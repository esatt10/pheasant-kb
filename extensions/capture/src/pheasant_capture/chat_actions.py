from __future__ import annotations

from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services.agent_act import (
    MAPPING,
    SOURCE,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    pick,
    text,
)
from pheasant.services.errors import InvalidRequest
from pheasant_capture import agent_log, browser_pages, rescue, service, trail
from pheasant_capture.ai_history import edits, forget, imports, marks, settings
from pheasant_capture.ai_history.errors import HistoryChanged
from pheasant_capture.ai_history.views import Filters

SAVED, TRAIL, HISTORY, PAGES = "Saved pages", "Your trail", "AI history", "Unread pages"


def _held(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    told = service.list_captures(context, knowledge_base=kb_id, limit=200)
    rows = told.get("captures") or told.get("items") or []
    held = pick(rows, value, "saved page", "title", "url", "capture_id")
    return {"_settled": {"page": held["title"] or held["url"], "capture_id": held["capture_id"]}}


def _save(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import address_check, session_settings, web_research
    from pheasant.web.reader import PageReader, PageRefused

    address = str(action["address"])
    if session_settings.web_is_off(context):
        raise InvalidRequest("Reading the web is locked off here, so nothing was sent.")
    address_check._public([address])
    try:
        page = PageReader.from_settings(web_research.current(context, kb_id)).read(address)
    except PageRefused as error:
        raise InvalidRequest(f"{address} {error}.") from error
    service.capture(
        context,
        service.CaptureRequest(
            url=page.url,
            title=page.title,
            text=page.text,
            note=action.get("note") or "",
            origin="added",
            knowledge_base=kb_id,
        ),
    )
    return f"{page.title or page.url} is saved."


def _private(context: Any, _kb: str, action: Values) -> str:
    service.set_capture_private(context, action["capture_id"], bool(action["private"]))
    who = "Only you" if action["private"] else "Everyone here"
    return f"{who} can find {action['page']}."


def _delete(context: Any, _kb: str, action: Values) -> str:
    service.delete_capture(context, action["capture_id"])
    return f"{action['page']} is removed."


def _trail_settings(context: Any, _kb: str, action: Values) -> str:
    trail.put_settings(context, dict(action["values"]))
    return "Your trail settings are changed."


def _trail_back(context: Any, kb_id: str, action: Values) -> Values:
    held = trail.get_settings(context)
    old = {key: held[key] for key in action["values"] if key in held}
    return back("capture.trail_settings", values=old)(context, kb_id, action)


def _noise(context: Any, _kb: str, action: Values) -> str:
    trail.remove(context, action["event"])
    return "It is out of your trail."


def _forget_trail(context: Any, _kb: str, action: Values) -> str:
    given = {key: action[key] for key in ("site", "since", "until", "url") if key in action}
    trail.forget(context, everything=bool(action.get("everything")), **given)
    return "That part of your trail is forgotten."


def _searches(context: Any, _kb: str, action: Values) -> str:
    names = ("agent", "repo", "query", "since", "until")
    given = {key: action[key] for key in names if key in action}
    agent_log.delete_searches(context, everything=bool(action.get("everything")), **given)
    return "Those agent searches are deleted."


def _dismiss(context: Any, _kb: str, action: Values) -> str:
    browser_pages.dismiss(
        context, action["source"], action.get("site"), drop_pages=bool(action.get("drop_pages"))
    )
    return "Those pages are set aside."


def _reopen(context: Any, _kb: str, action: Values) -> str:
    browser_pages.reopen(context, action["source"], action.get("site"))
    return "Those pages are asked for again."


def _rescue(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    rows = [
        {**site, "source": local_name(group["source"])}
        for group in browser_pages.groups(context, kb_id, statuses=("open", "done"))
        for site in group["sites"]
    ]
    held = pick(rows, value, "site", "site", "job_id")
    return {"_settled": {"site": held["site"], "job": held["job_id"]}}


def _every(context: Any, _kb: str, action: Values) -> str:
    rescue.set_every_sync(context, action["job"], bool(action["on"]))
    said = "at every sync" if action["on"] else "only when you ask"
    return f"Pages of {action['site']} are read with your browser {said}."


def _checked(context: Any, _kb: str, action: Values) -> str:
    rescue.check_page(context, action["job"], action["address"])
    return "The page is shared here."


def _history_settings(context: Any, _kb: str, action: Values) -> str:
    settings.put(context, dict(action["values"]))
    return "Your AI history settings are changed."


def _history_back(context: Any, kb_id: str, action: Values) -> Values:
    held = settings.get(context)
    old = {key: held[key] for key in action["values"] if key in held}
    return back("capture.history_settings", values=old)(context, kb_id, action)


def _apart(context: Any, _kb: str, action: Values) -> str:
    edits.keep_apart(context, action["suggestion"])
    return "They stay two channels."


def _mark(context: Any, _kb: str, action: Values) -> str:
    marks.mark(context, action["line"], action["mark"], action.get("note") or "")
    return "The line is marked."


def _edit(context: Any, _kb: str, action: Values) -> str:
    try:
        edits.change(
            context,
            action["kind"],
            action["item"],
            action["change"],
            int(action["revision"]),
            **dict(action.get("with_values") or {}),
        )
    except HistoryChanged:
        raise InvalidRequest("It changed since you looked. Look again first.") from None
    return "It is changed."


def _undo(context: Any, _kb: str, action: Values) -> str:
    try:
        edits.undo(context, action["change"])
    except HistoryChanged:
        raise InvalidRequest("It changed since then, so that change stays.") from None
    return "That change is undone."


def _filters(action: Values) -> Filters:
    held = {key: action[key] for key in Filters.__dataclass_fields__ if key in action}
    return Filters(**held)


def _forget(context: Any, _kb: str, action: Values) -> str:
    forget.forget(context, _filters(action), everything=bool(action.get("everything")))
    return "It is forgotten here."


def _preview(context: Any, _kb: str, action: Values) -> Values:
    told = forget.forget(
        context, _filters(action), everything=bool(action.get("everything")), preview=True
    )
    rows = [
        (str(key).replace("_", " ").capitalize(), str(value))
        for key, value in told.items()
        if isinstance(value, int) and not isinstance(value, bool)
    ]
    return {"rows": rows}


def _import(keep: bool) -> Any:
    def run(context: Any, _kb: str, action: Values) -> str:
        if keep:
            imports.keep_import(
                context, action["import_id"], take_names=bool(action.get("take_names"))
            )
            return "The import is kept."
        imports.discard(context, action["import_id"])
        return "The preview is thrown away."

    return run


_PAGE = text("page", "the saved page", find=_held, holds=("capture_id",))
_SOURCE = Take("source", "the source", SOURCE, label="Source")
_SITE = text("site", "one site of it", needed=False)
_ALL = Take("everything", "whether it is all of it", YES, needed=False, label="All of it")
_SINCE = text("since", "from when", needed=False)
_UNTIL = text("until", "until when", needed=False)
_IMPORT = text("import_id", "the import's id")

ACTIONS = (
    act(
        "save_page",
        "Read one web page and save it, with a note.",
        "Save {address}",
        "Save it",
        _save,
        text("address", "the page's address"),
        text("note", "a note", needed=False),
        area=SAVED,
        level=3,
        right=USE,
        undo="Remove the saved page",
        example="Save https://example.com/guide with the note read this first",
        covers=("POST /captures", "capture_page", "add_page"),
    ),
    act(
        "page_privacy",
        "Say whether only the person can find a page they saved.",
        "Change who can find {page}",
        "Change it",
        _private,
        _PAGE,
        Take("private", "whether only you can find it", YES, label="Only you"),
        area=SAVED,
        level=4,
        right=USE,
        undo="Set it back",
        example="Keep the page I saved about pricing to myself",
        covers=("PATCH /captures/{capture_id}",),
        returns=lambda c, kb, a: back(
            "capture.page_privacy", "page", "capture_id", private=not a["private"]
        )(c, kb, a),
    ),
    act(
        "remove_page",
        "Remove a page the person saved.",
        "Remove {page}",
        "Remove it",
        _delete,
        _PAGE,
        area=SAVED,
        level=5,
        right=USE,
        undo="No undo: save the page again",
        example="Remove the page I saved about pricing",
        covers=("DELETE /captures/{capture_id}",),
    ),
    act(
        "trail_settings",
        "Change what the person's trail keeps, such as sites to leave out or how many days.",
        "Change what your trail keeps",
        "Change it",
        _trail_settings,
        Take("values", "the settings", MAPPING),
        area=TRAIL,
        level=4,
        right=USE,
        undo="Set the old values",
        example="Keep my trail for 30 days",
        covers=("PUT /trail/settings", "trail_settings"),
        whole=True,
        returns=_trail_back,
    ),
    act(
        "trail_noise",
        "Take one thing out of the person's trail.",
        "Take one thing out of your trail",
        "Take it out",
        _noise,
        text("event", "its id in the trail"),
        area=TRAIL,
        level=5,
        right=USE,
        undo="No undo: visit the page again",
        example="Take that page out of my trail",
        covers=("POST /trail/{event_id}/remove", "remove_from_trail"),
        whole=True,
    ),
    act(
        "forget_trail",
        "Forget part of the person's trail: a site, a time, a page, or all of it.",
        "Forget part of your trail",
        "Forget it",
        _forget_trail,
        _SITE,
        text("url", "one page", needed=False),
        _SINCE,
        _UNTIL,
        _ALL,
        area=TRAIL,
        level=5,
        right=USE,
        undo="No undo: it is gone for good",
        example="Forget my trail on example.com",
        covers=("DELETE /trail", "forget_trail"),
        whole=True,
        schedulable=False,
    ),
    act(
        "clear_agent_searches",
        "Delete the log of what the person's agents searched for.",
        "Delete logged agent searches",
        "Delete them",
        _searches,
        text("agent", "one agent", needed=False),
        text("repo", "one repository", needed=False),
        text("query", "words they searched for", needed=False),
        _SINCE,
        _UNTIL,
        _ALL,
        area=TRAIL,
        level=5,
        right=USE,
        undo="No undo: they are gone for good",
        example="Clear all my agent searches",
        covers=("DELETE /agent-searches",),
        whole=True,
        schedulable=False,
    ),
    act(
        "set_pages_aside",
        "Set aside pages that a sync could not read.",
        "Set aside the unread pages of {source}",
        "Set them aside",
        _dismiss,
        _SOURCE,
        _SITE,
        Take("drop_pages", "whether they also leave the source", YES, needed=False),
        area=PAGES,
        level=3,
        right=USE,
        undo="Ask for them again",
        example="Set aside the unread pages of docs",
        covers=("POST /browser-jobs/dismiss",),
        returns=back("capture.ask_for_pages", "source", "site"),
    ),
    act(
        "ask_for_pages",
        "Ask again for unread pages that were set aside.",
        "Ask again for the unread pages of {source}",
        "Ask again",
        _reopen,
        _SOURCE,
        _SITE,
        area=PAGES,
        level=3,
        right=USE,
        undo="Set them aside",
        example="Ask again for the unread pages of docs",
        covers=("POST /browser-jobs/reopen",),
        returns=back("capture.set_pages_aside", "source", "site"),
    ),
    act(
        "read_every_sync",
        "Say whether a site's unread pages are read with the browser at every sync.",
        "Read {site} with your browser",
        "Set it",
        _every,
        text("site", "the site", find=_rescue, holds=("job",)),
        Take("on", "whether it is done at every sync", YES, label="Every sync"),
        area=PAGES,
        level=3,
        right=USE,
        undo="Set it back",
        example="Read example.com with my browser at every sync",
        covers=("PUT /browser-jobs/{job_id}/every-sync",),
        returns=lambda c, kb, a: back("capture.read_every_sync", "site", "job", on=not a["on"])(
            c, kb, a
        ),
    ),
    act(
        "share_checked_page",
        "Share a page the person's browser read, once they checked it.",
        "Share a page of {site} you checked",
        "Share it",
        _checked,
        text("site", "the site", find=_rescue, holds=("job",)),
        text("address", "the page's address"),
        area=PAGES,
        level=4,
        right=USE,
        undo="Remove the document",
        example="Share the page of example.com that I checked",
        covers=("POST /browser-jobs/{job_id}/check",),
        warn="Everyone who can open this knowledge base can read it.",
        schedulable=False,
    ),
    act(
        "history_settings",
        "Change what AI history keeps: products, pauses, reminders.",
        "Change your AI history settings",
        "Change them",
        _history_settings,
        Take("values", "the settings", MAPPING),
        area=HISTORY,
        level=4,
        right=USE,
        undo="Set the old values",
        example="Pause my AI history",
        covers=("PUT /ai-history/settings",),
        whole=True,
        returns=_history_back,
    ),
    act(
        "keep_channels_apart",
        "Say that two channels AI history wants to join are different.",
        "Keep two channels apart",
        "Keep them apart",
        _apart,
        text("suggestion", "the suggestion's id"),
        area=HISTORY,
        level=3,
        right=USE,
        undo="Join them by hand",
        example="Keep those two channels apart",
        covers=("POST /ai-history/suggestions/dismiss",),
        whole=True,
    ),
    act(
        "mark_line",
        "Confirm a line of an old conversation, or mark it wrong.",
        "Mark a line of your AI history",
        "Mark it",
        _mark,
        text("line", "the line's id"),
        choice("mark", "the mark", *marks.MARKS),
        text("note", "a note", needed=False),
        area=HISTORY,
        level=3,
        right=USE,
        undo="Mark it the other way",
        example="Mark that line of my history as wrong",
        covers=("POST /ai-history/turns/{turn_id}/mark",),
        whole=True,
    ),
    act(
        "change_history",
        "Rename, join, split or move a channel, conversation or topic of AI history.",
        "Change {item} in your AI history",
        "Change it",
        _edit,
        choice("kind", "what it is", "channel", "conversation", "topic"),
        text("item", "its id"),
        text("change", "what to do, such as rename, join, split or move"),
        text("revision", "its revision"),
        Take("with_values", "the new name or place", MAPPING, needed=False),
        area=HISTORY,
        level=3,
        right=USE,
        undo="Undo that change",
        example="Rename that channel to billing",
        covers=("PATCH /ai-history/{kind}/{item_id}", "ai_history"),
        whole=True,
    ),
    act(
        "undo_history_change",
        "Undo a change to the names or grouping of AI history.",
        "Undo a change to your AI history",
        "Undo it",
        _undo,
        text("change", "the change's id"),
        area=HISTORY,
        level=3,
        right=USE,
        undo="Make the change again",
        example="Undo that rename in my history",
        covers=("POST /ai-history/changes/{change_id}/undo",),
        whole=True,
    ),
    act(
        "forget_history",
        "Forget part of AI history: a product, channel, topic, conversation, a time, or all.",
        "Forget part of your AI history",
        "Forget it",
        _forget,
        *(
            text(name, f"one {name}", needed=False)
            for name in ("product", "channel", "topic", "conversation")
        ),
        _SINCE,
        _UNTIL,
        _ALL,
        area=HISTORY,
        level=5,
        right=USE,
        undo="No undo from here: it leaves every copy",
        example="Forget my history of the channel billing",
        covers=("DELETE /ai-history",),
        warn="It leaves every copy here.",
        whole=True,
        schedulable=False,
        look=_preview,
    ),
    act(
        "keep_import",
        "Keep an AI history import after looking at its preview.",
        "Keep an import",
        "Keep it",
        _import(True),
        _IMPORT,
        Take("take_names", "whether to use its names", YES, needed=False),
        area=HISTORY,
        level=4,
        right=USE,
        undo="Forget what it brought",
        example="Keep that history import",
        covers=("POST /ai-history/imports/{import_id}/store",),
        whole=True,
        schedulable=False,
    ),
    act(
        "discard_import",
        "Throw away the preview of an AI history import.",
        "Throw a preview away",
        "Throw it away",
        _import(False),
        _IMPORT,
        area=HISTORY,
        level=3,
        right=USE,
        undo="No undo: send the file again",
        example="Throw that history import away",
        covers=("DELETE /ai-history/imports/{import_id}",),
        whole=True,
    ),
)

COLLECTS = "The browser extension or an agent's hook reports it as it happens."
TOKEN = "The person's own browser sends the page, with a token for that one job."
PERSON_ONLY = {
    "POST /trail/events": COLLECTS,
    "POST /trail/agent-events": COLLECTS,
    "POST /trail/note": COLLECTS,
    "trail_note": COLLECTS,
    "log_agent_search": COLLECTS,
    "POST /browser-jobs/{job_id}/token": TOKEN,
    "POST /browser-jobs/{job_id}/items": TOKEN,
    "POST /browser-jobs/{job_id}/archive": TOKEN,
    "POST /ai-history/imports": "It takes a file from the person's own device.",
    "POST /ai-history/context": "It is a look, asked for the same way as any question.",
}
