from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pheasant.extensions import ChatAction
from pheasant.services import wiki, wiki_text
from pheasant.services.errors import InvalidRequest

AREA = "Wiki"
STEWARD, ADMIN = "artifacts.manage", "security.manage"
MOST_PAGES = 25
MOST_SENTENCES = 60
Values = Mapping[str, Any]


def _page(context: Any, name: Any) -> dict[str, Any]:
    said = " ".join(str(name or "").split())
    if not said:
        raise InvalidRequest("Say which wiki page.")
    pages = wiki.index(context)["pages"]
    exact = [one for one in pages if said.lower() in (one["slug"], one["title"].lower())]
    near = exact or [one for one in pages if said.lower() in one["title"].lower()]
    if not near:
        raise InvalidRequest(f"The wiki has no page called “{said}”.")
    if len(near) > 1:
        named = ", ".join(one["title"] for one in near[:5])
        raise InvalidRequest(f"“{said}” could be {named}. Say which page.")
    return near[0]


def _one(context: Any, _kb: str, values: Values) -> dict[str, Any]:
    return {"page": _page(context, values.get("page"))["slug"]}


def _many(context: Any, _kb: str, values: Values) -> dict[str, Any]:
    said = values.get("pages") or values.get("page")
    names = [said] if isinstance(said, str) else list(said or [])
    if not 0 < len(names) <= wiki.MAX_LISTED:
        raise InvalidRequest(f"Name 1 to {wiki.MAX_LISTED} wiki pages.")
    return {"pages": sorted({_page(context, name)["slug"] for name in names})}


def _nothing(context: Any, _kb: str, _values: Values) -> dict[str, Any]:
    wiki.status(context)
    return {}


def _title(context: Any, slug: str) -> tuple[str, int]:
    page = _page(context, slug)
    return page["title"], page["revision"]


def _page_card(
    title: str, confirm: str, after: str
) -> Callable[[Any, str, Values], dict[str, Any]]:
    def card(context: Any, _kb: str, action: Values) -> dict[str, Any]:
        name, revision = _title(context, action["page"])
        return {
            "title": title.format(name),
            "confirm": confirm,
            "rows": [("Page", name), ("After", after)],
            "state": revision,
        }

    return card


def _money(value: float | None) -> str:
    if value is None:
        return "Unknown: the model has no stated price"
    return "Under 1 cent" if value < 0.01 else f"About ${value:.2f}"


def _limit(context: Any, _kb: str, values: Values) -> dict[str, Any]:
    told = wiki.estimate(context)
    if not told["pages"]:
        raise InvalidRequest("Every subject already has its page.")
    if told["each"] is None:
        raise InvalidRequest("The model has no stated price, so a limit could not be held.")
    try:
        most = float(values.get("limit") or max(0.05, round(told["cost"] * 1.5 + 0.005, 2)))
    except (TypeError, ValueError):
        raise InvalidRequest("Say the most it may cost, in dollars.") from None
    return {"limit": most}


def _build_card(context: Any, _kb: str, action: Values) -> dict[str, Any]:
    told = wiki.estimate(context)
    count = f"{told['pages']} page" + ("" if told["pages"] == 1 else "s")
    return {
        "title": f"Write {count} in the wiki",
        "confirm": "Write them",
        "rows": [
            ("Pages", count),
            ("Likely cost", _money(told["cost"])),
            ("At most", f"${float(action['limit']):.2f}"),
        ],
        "state": told["pages"],
    }


def _build(context: Any, _kb: str, action: Values) -> str:
    told = wiki.build(context, limit=float(action["limit"]))
    return f"{told['pages']} wiki pages are being written. They stop at ${told['limit']:.2f}."


def _pause_card(paused: bool) -> Callable[[Any, str, Values], dict[str, Any]]:
    def card(context: Any, _kb: str, _action: Values) -> dict[str, Any]:
        after = "Pages stay as they are" if paused else "Pages follow their sources again"
        return {
            "title": "Pause the wiki" if paused else "Resume the wiki",
            "confirm": "Pause" if paused else "Resume",
            "rows": [("After", after)],
            "state": wiki.status(context)["state"] == "paused",
        }

    return card


def _pause(paused: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, _action: Values) -> str:
        wiki.pause(context, paused)
        return "The wiki is paused." if paused else "The wiki follows its sources again."

    return run


def _decide(publish: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        title, revision = _title(context, action["page"])
        wiki.decide(context, action["page"], publish, revision=revision)
        return f"{title} is published." if publish else f"The new version of {title} is dropped."

    return run


def _undo(context: Any, _kb: str, action: Values) -> str:
    title, revision = _title(context, action["page"])
    wiki.undo(context, action["page"], revision=revision)
    return f"The last change to {title} is taken back."


def _sentence(context: Any, kb: str, values: Values) -> dict[str, Any]:
    slug = _one(context, kb, values)["page"]
    old = " ".join(str(values.get("old") or "").split())
    new = " ".join(str(values.get("new") or "").split())
    if not old:
        raise InvalidRequest("Say which sentence, as it stands on the page.")
    held = [unit for unit in wiki_text.units(wiki.read(context, slug)) if not unit.get("cells")]
    fits = [one for one in held if old.lower() in one["text"].lower()]
    if len(fits) != 1:
        count = "no sentence has" if not fits else f"{len(fits)} sentences have"
        raise InvalidRequest(f"On that page {count} those words. Copy the whole sentence.")
    return {"page": slug, "sentence": fits[0]["id"], "old": fits[0]["text"], "new": new}


def _edit_card(context: Any, _kb: str, action: Values) -> dict[str, Any]:
    name, revision = _title(context, action["page"])
    new = action.get("new")
    return {
        "title": f"Change a sentence in {name}" if new else f"Remove a sentence from {name}",
        "confirm": "Change it" if new else "Remove it",
        "rows": [("Now", action["old"]), *([("New", new)] if new else [])],
        "state": revision,
    }


def _edit(context: Any, _kb: str, action: Values) -> str:
    title, revision = _title(context, action["page"])
    new = str(action.get("new") or "")
    page = wiki.edit(context, action["page"], action["sentence"], new, revision=revision)
    unit = next((u for u in wiki_text.units(page) if u["id"] == action["sentence"]), None)
    if unit is None:
        return f"The sentence is gone from {title}."
    if unit["state"] == "backed":
        return f"{title} is changed, and its documents back the new sentence."
    return f"{title} is changed. Its documents don't fully back the new sentence, so it is marked."


def _subject(_context: Any, _kb: str, values: Values) -> dict[str, Any]:
    said = " ".join(str(values.get("subject") or values.get("page") or "").split())[:80]
    if not said:
        raise InvalidRequest("Say which subject.")
    return {"subject": said}


def _plan_card(title: str, after: str) -> Callable[[Any, str, Values], dict[str, Any]]:
    def card(_context: Any, _kb: str, action: Values) -> dict[str, Any]:
        return {
            "title": title.format(action["subject"]),
            "confirm": "Keep it" if "keep" in title.lower() else "Drop it",
            "rows": [("Subject", action["subject"]), ("After", after)],
        }

    return card


def _plan(what: str, says: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        return says.format(wiki.plan(context, what, action["subject"])["title"])

    return run


def _remove_card(context: Any, _kb: str, action: Values) -> dict[str, Any]:
    from pheasant.services import agent_settings

    pages = [_page(context, slug) for slug in action["pages"]]
    count = "1 wiki page" if len(pages) == 1 else f"{len(pages)} wiki pages"
    days = agent_settings.rules(context).hold_days
    return {
        "title": f"Delete {count}",
        "confirm": "Delete",
        "rows": [("Pages", ", ".join(one["title"] for one in pages)), ("Kept for", f"{days} days")],
        "warnings": ["Nobody can read them from now on, and they aren't written again."],
        "danger": True,
        "state": [[one["slug"], one["revision"]] for one in pages],
        "items": [{"address": one["title"], "kind": "wiki page"} for one in pages],
    }


def _remove(context: Any, _kb: str, action: Values) -> str:
    gone = wiki.remove(context, list(action["pages"]))
    count = "1 wiki page is" if len(gone["removed"]) == 1 else f"{len(gone['removed'])} pages are"
    return f"{count} deleted. You can bring them back until {gone['until'][:10]}."


def _restorable(context: Any, _kb: str, values: Values) -> dict[str, Any]:
    said = values.get("pages") or values.get("page")
    names = [said] if isinstance(said, str) else list(said or [])
    return {"pages": wiki.removed(context, names)}


def _restore_card(_context: Any, _kb: str, action: Values) -> dict[str, Any]:
    return {
        "title": "Bring back deleted wiki pages",
        "confirm": "Bring back",
        "rows": [("Pages", ", ".join(action["pages"])), ("After", "Everyone can read them again")],
    }


def _restore(context: Any, _kb: str, action: Values) -> str:
    back = wiki.restore(context, list(action["pages"]))["restored"]
    return f"{len(back)} wiki {'page is' if len(back) == 1 else 'pages are'} back."


def _back(do: str, *names: str) -> Callable[[Any, str, Values], dict[str, Any]]:
    def undo(_context: Any, kb_id: str, action: Values) -> dict[str, Any]:
        return {"do": do, "knowledge_base": kb_id, **{name: action[name] for name in names}}

    return undo


def _action(name: str, does: str, fields: str, *calls: Any, **more: Any) -> ChatAction:
    return ChatAction(
        name, does, tuple(more.pop("takes", ())), fields, *calls, area=AREA, plain=False, **more
    )


ACTIONS = (
    _action(
        "wiki.build",
        "Write the wiki pages that are missing.",
        "limit (the most it may cost in dollars, only if they said one)",
        _limit,
        _build_card,
        _build,
        takes=("limit",),
        level=4,
        right=ADMIN,
        undo="Pause it; pages it wrote can be deleted",
        example="Write the missing wiki pages",
    ),
    _action(
        "wiki.pause",
        "Stop the wiki from changing its pages.",
        "",
        _nothing,
        _pause_card(True),
        _pause(True),
        level=3,
        right=ADMIN,
        undo="Resume it",
        example="Pause the wiki",
        back=_back("wiki.resume"),
    ),
    _action(
        "wiki.resume",
        "Let the wiki change its pages again.",
        "",
        _nothing,
        _pause_card(False),
        _pause(False),
        level=3,
        right=ADMIN,
        undo="Pause it",
        example="Resume the wiki",
        back=_back("wiki.pause"),
    ),
    _action(
        "wiki.publish",
        "Publish the version of a wiki page that waits for a steward.",
        "page",
        _one,
        _page_card("Publish the new version of {}", "Publish", "Everyone reads the new version"),
        _decide(True),
        takes=("page",),
        level=3,
        right=STEWARD,
        undo="Take the change back",
        example="Publish the wiki page on margins",
        back=_back("wiki.undo", "page"),
    ),
    _action(
        "wiki.turn_down",
        "Drop the version of a wiki page that waits for a steward.",
        "page",
        _one,
        _page_card("Drop the new version of {}", "Drop it", "Readers keep the version they have"),
        _decide(False),
        takes=("page",),
        level=3,
        right=STEWARD,
        undo="Publish the change after all, from the page's history",
        example="Turn down the waiting wiki page on margins",
    ),
    _action(
        "wiki.undo",
        "Take back the last change to a wiki page.",
        "page",
        _one,
        _page_card("Take back the last change to {}", "Take it back", "The version before it"),
        _undo,
        takes=("page",),
        level=3,
        right=STEWARD,
        undo="Take the undo back",
        example="Undo the last change to the wiki page on margins",
    ),
    _action(
        "wiki.edit",
        "Change or remove one sentence of a wiki page. Leave new out to remove it.",
        "page, old (the sentence as it stands), new (the sentence it should become)",
        _sentence,
        _edit_card,
        _edit,
        takes=("page", "sentence", "old", "new"),
        level=3,
        right=STEWARD,
        undo="Take the change back",
        example="On the wiki page about margins, change the first sentence to ...",
        back=_back("wiki.undo", "page"),
    ),
    _action(
        "wiki.pin",
        "Make sure a subject has a wiki page.",
        "subject",
        _subject,
        _plan_card("Keep a wiki page on {}", "It gets a page and keeps it"),
        _plan("pin", "{} keeps a wiki page."),
        takes=("subject",),
        level=3,
        right=STEWARD,
        undo="Drop the subject",
        example="Keep a wiki page on supplier risk",
        back=_back("wiki.drop", "subject"),
    ),
    _action(
        "wiki.drop",
        "Stop having a wiki page on a subject.",
        "subject",
        _subject,
        _plan_card("Drop the wiki page on {}", "Nobody sees the page, and it isn't written again"),
        _plan("drop", "{} no longer has a wiki page."),
        takes=("subject",),
        level=3,
        right=STEWARD,
        undo="Keep the subject",
        example="The wiki doesn't need a page on lunch menus",
        back=_back("wiki.pin", "subject"),
    ),
    _action(
        "wiki.remove",
        "Delete wiki pages.",
        "pages (list of page names)",
        _many,
        _remove_card,
        _remove,
        takes=("pages",),
        level=5,
        right=ADMIN,
        undo="Bring them back while they are held",
        example="Delete the wiki page on lunch menus",
        back=_back("wiki.restore", "pages"),
    ),
    _action(
        "wiki.restore",
        "Bring back deleted wiki pages.",
        "pages (list of page names)",
        _restorable,
        _restore_card,
        _restore,
        takes=("pages",),
        level=3,
        right=ADMIN,
        undo="Delete them again",
        example="Bring back the wiki page on lunch menus",
    ),
)


def look(context: Any, values: Values) -> dict[str, Any]:
    if str(values.get("held") or "").lower() in ("true", "yes", "1"):
        waiting = wiki.held(context)["held"]
        names = ("title", "why", "added", "removed")
        return {"waiting": [{k: one[k] for k in names} for one in waiting[:MOST_PAGES]]}
    if named := values.get("page"):
        page = wiki.read(context, _page(context, named)["slug"])
        said = [
            {
                "says": unit["text"],
                "sources": [s["path"] for s in page["sources"] if s["index"] in unit["citations"]],
                **({"mark": unit["state"]} if unit["state"] != "backed" else {}),
            }
            for unit in wiki_text.units(page)[:MOST_SENTENCES]
        ]
        changed = [{k: one.get(k) for k in ("at", "did", "sources")} for one in page["log"][:5]]
        return {"page": page["title"], "sentences": said, "what_changed": changed}
    told = wiki.index(context, query=str(values.get("contains") or ""))
    return {
        "status": {k: told["wiki"][k] for k in ("enabled", "state", "pages", "held", "progress")},
        "pages": [
            {k: one.get(k) for k in ("title", "summary", "documents", "updated_at")}
            for one in told["pages"][:MOST_PAGES]
        ],
        "total": len(told["pages"]),
    }
