from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from pheasant.services import ServiceContext

KEYWORD = "draft"


def run(context: ServiceContext, request: Any, text: str) -> dict[str, Any]:
    from pheasant.services import composed_storage, fluid_cut, kb_scope

    named = (request.knowledge_base or "").strip() or kb_scope.requested()
    composed = named and fluid_cut.is_virtual(context, named) and not kb_scope.storing()
    opened = composed_storage.opened(context, named, writing=True) if composed else nullcontext()
    with opened or nullcontext():
        return _run(context, request, " ".join(str(text or "").split()))


def _run(context: ServiceContext, request: Any, text: str) -> dict[str, Any]:
    from pheasant.services import drafts
    from pheasant.services.draft_store import Caller

    caller = Caller(
        principal=request.principal,
        groups=request.principal_groups,
        channel=request.channel,
    )
    last = next(
        (turn for turn in reversed(request.history or []) if str(turn.get("answer") or "")), None
    )
    if not text and last is None:
        return _recent(drafts.listing(context, caller, limit=8))
    draft = drafts.create(
        context,
        drafts.NewDraft(
            request=text or str((last or {}).get("question") or ""),
            text=None if text else str((last or {}).get("answer") or ""),
            citations=None if text else _cited(last),
            conversation_id=request.conversation_id,
            within={
                "source_name": request.source_name,
                "source_names": list(request.source_names or []),
                "source_types": list(request.source_types or []),
                "exclude_documents": list(request.exclude_documents or []),
                "path_prefix": request.path_prefix,
            },
        ),
        caller,
    )
    return {"text": started(draft), "draft": card(draft)}


def _cited(turn: dict[str, Any] | None) -> list[dict[str, Any]]:
    held = (turn or {}).get("citations")
    return [c for c in held if isinstance(c, dict)][:40] if isinstance(held, list) else []


def card(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": draft["id"],
        "title": draft["title"],
        "form": draft["form"]["name"],
        "status": draft["status"],
        "revision": draft["revision"],
        "knowledge_base": draft["knowledge_base"],
        "questions": draft["questions"],
        "assumptions": draft["assumptions"],
        "outline": [
            {
                "id": section["id"],
                "title": section["title"],
                "job": section["job"],
                "passages": len(section["passages"]),
                "support": section["support"],
            }
            for section in draft["sections"]
        ],
    }


def _plain(text: Any) -> str:
    return " ".join(str(text or "").split()).replace("[", "(").replace("]", ")")


def started(draft: dict[str, Any]) -> str:
    form = str(draft["form"]["name"] or "draft").lower()
    article = "an" if form[:1] in "aeiou" else "a"
    lines = [
        f"I've started **{_plain(draft['title'])}** as {article} {form}. "
        "Nothing is written until you approve the outline.",
        "",
    ]
    for section in draft["sections"]:
        count = len(section["passages"])
        backing = f"{count} passage{'s' if count != 1 else ''}" if count else "no passages yet"
        thin = ", thin" if count and section["support"] == "thin" else ""
        lines.append(
            f"- **{_plain(section['title'])}:** {_plain(section['job'])} ({backing}{thin})"
        )
    asked = draft["questions"]
    if asked:
        lines += ["", "Before I write:", ""]
        for number, question in enumerate(asked, 1):
            options = ", ".join(_plain(option["label"]) for option in question["options"])
            lines.append(f"{number}. {_plain(question['text'])} ({options})")
        lines += ["", "Skip any of them and I'll choose, and mark it as assumed."]
    return "\n".join(lines)


def _recent(found: dict[str, Any]) -> dict[str, Any]:
    if not found["drafts"]:
        return {
            "text": "There are no drafts here yet. Type `@draft` and what you need, like "
            "`@draft a decision memo on moving the nightly restart`."
        }
    lines = ["Your recent drafts:", ""]
    for draft in found["drafts"]:
        support = draft.get("support") or {}
        state = (
            f"{support['backed_percent']}% backed" if support.get("total") else "not written yet"
        )
        lines.append(f"- **{_plain(draft['title'])}:** {state} (`{draft['id']}`)")
    return {"text": "\n".join(lines), "drafts": found["drafts"]}
