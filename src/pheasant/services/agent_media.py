from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pheasant.extensions import ChatAction
from pheasant.media.captions import clock
from pheasant.registry.kb_names import local_name
from pheasant.services import media_links, media_view, media_work
from pheasant.services.agent_act import (
    ADMIN,
    LIST,
    NUMBER,
    SOURCES,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    source,
    text,
)
from pheasant.services.errors import InvalidRequest

AREA = "Pages, pictures and video"
ADDRESSES = Take("addresses", "the addresses of the videos", LIST, label="Addresses")
DOCUMENT = text("document", "the file", label="File")


def _time(_context: Any, _kb: str, said: Any) -> int:
    match = re.fullmatch(r"(?:(?:(\d+):)?(\d{1,2}):)?(\d+)", str(said).strip())
    if match is None:
        raise InvalidRequest("Say the time as minutes and seconds, like 12:40.")
    hours, minutes, seconds = (int(held or 0) for held in match.groups())
    return (hours * 3600 + minutes * 60 + seconds) * 1000


def _place(kb_id: str, action: Values) -> media_view.PlaceRequest:
    return media_view.PlaceRequest(
        document=action["document"], source_name=action.get("source"), knowledge_base=kb_id
    )


def _money(dollars: float) -> str:
    return "Under 1 cent" if dollars < 0.01 else f"About ${dollars:.2f}"


def _checked(context: Any, kb_id: str, action: Values) -> Values:
    told = media_links.check(context, action["addresses"], kb_id, allow_private=False)
    rows = [
        (one.get("title") or one.get("url") or one["address"], one["says"]) for one in told["links"]
    ]
    warnings = []
    if told["needs_approval"]:
        warnings.append("This costs more than the limit, so an Admin must say yes before reading.")
    return {"rows": [*rows, ("Likely cost", _money(told["dollars"]))], "warnings": warnings}


def _add(context: Any, kb_id: str, action: Values) -> str:
    done = media_links.add(context, action["addresses"], kb_id, allow_private=False)
    many = len(done["added"])
    said = f"{many} {'video is' if many == 1 else 'videos are'} added."
    if done["refused"]:
        said += " " + " ".join(one["says"] for one in done["refused"])
    return said


def _remove(context: Any, kb_id: str, action: Values) -> str:
    gone = media_links.remove(context, action["addresses"], kb_id)["removed"]
    return f"{len(gone)} {'video is' if len(gone) == 1 else 'videos are'} removed."


def _waiting(context: Any, kb_id: str, action: Values) -> Values:
    told = media_work.status(context, kb_id, action.get("source"))
    if not told["needs_approval"]:
        raise InvalidRequest("Nothing waits for a yes.")
    rows = [("Waiting", told["waiting"]), ("Likely cost", _money(told["approval_dollars"]))]
    return {"rows": rows, "state": told["approval_dollars"]}


def _approve(context: Any, kb_id: str, action: Values) -> str:
    media_work.approve(context, kb_id, action.get("source"), action.get("most"))
    return "They are being read now."


def _retry(context: Any, kb_id: str, action: Values) -> str:
    media_work.retry(context, _place(kb_id, action))
    return f"{action['document']} is read again."


def _span(_context: Any, _kb: str, action: Values) -> Values:
    return {
        "names": {"start": clock(action["start"]), "end": clock(action["end"])},
    }


def _mark(verdict: str, says: str) -> Any:
    def run(context: Any, kb_id: str, action: Values) -> str:
        media_work.mark(context, _place(kb_id, action), action["start"], action["end"], verdict)
        return says.format(
            start=clock(action["start"]), end=clock(action["end"]), document=action["document"]
        )

    return run


def _swap(do: str) -> Any:
    def undo(_context: Any, kb_id: str, action: Values) -> Values:
        return {
            "do": do,
            "knowledge_base": kb_id,
            "document": action["document"],
            **({"source": action["source"]} if action.get("source") else {}),
            "start": clock(action["start"]),
            "end": clock(action["end"]),
        }

    return undo


def _source(context: Any, kb_id: str, action: Values) -> str:
    changes = {name: action[name] for name in ("needs_speakers", "sponsors") if name in action}
    media_work.choose(context, action["source"], changes, kb_id)
    return f"{local_name(action['source'])} is changed."


def _source_back(context: Any, kb_id: str, action: Values) -> Values:
    from pheasant.persistence import media_tables

    held = media_tables.source_choices(context.state, action["source"])
    old = {name: held[name] for name in ("needs_speakers", "sponsors") if name in action}
    return back("media.source", "source", **old)(context, kb_id, action)


def _found(dismiss: bool) -> Any:
    def run(context: Any, kb_id: str, action: Values) -> str:
        done = media_links.take_found(context, action["addresses"], kb_id, dismiss=dismiss)
        if dismiss:
            return f"{len(done['urls'])} found videos are left out."
        return f"{len(done['added'])} found videos are added."

    return run


def _note(context: Any, kb_id: str, action: Values) -> str:
    media_links.note(context, _place(kb_id, action), action["start"], action["text"])
    return f"Your note at {clock(action['start'])} is kept."


def _note_row(context: Any, kb_id: str, action: Values) -> Mapping[str, Any]:
    told = media_view.record(context, _place(kb_id, action))
    held = (told.get("link") or {}).get("notes") or []
    fits = [one for one in held if int(one["at_ms"]) // 1000 == action["start"] // 1000]
    if len(fits) != 1:
        raise InvalidRequest(f"There is no single note at {clock(action['start'])}.")
    return fits[0]


def _note_seen(context: Any, kb_id: str, action: Values) -> Values:
    row = _note_row(context, kb_id, action)
    return {"names": {"start": clock(action["start"])}, "rows": [("Note", row["text"])]}


def _drop_note(context: Any, kb_id: str, action: Values) -> str:
    row = _note_row(context, kb_id, action)
    media_links.drop_note(context, _place(kb_id, action), row["id"])
    return f"The note at {clock(action['start'])} is deleted."


def _google(context: Any, kb_id: str, action: Values) -> str:
    media_links.ask_google(context, _place(kb_id, action))
    return f"Google's notes on {action['document']} are kept, marked as Google's."


START = text("start", "the time it starts, like 12:40", label="From", find=_time)
END = text("end", "the time it ends, like 13:55", label="To", find=_time)
IN = source(needed=False, said="the source, if several hold it")

ACTIONS: tuple[ChatAction, ...] = (
    act(
        "media.add_links",
        "Add videos, podcasts or sound files by their web address.",
        "Add these videos",
        "Add them",
        _add,
        ADDRESSES,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Remove them",
        example="Add the video https://example.com/tour.mp4",
        covers=("POST /media/links",),
        look=_checked,
        cost="Speech and pictures, for each minute of a file that can be read",
        returns=back("media.remove_links", "addresses"),
    ),
    act(
        "media.remove_links",
        "Remove videos that were added by their web address.",
        "Remove these videos",
        "Remove them",
        _remove,
        ADDRESSES,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Add them again",
        example="Remove the video https://example.com/tour.mp4",
        covers=("POST /media/links/remove",),
        returns=back("media.add_links", "addresses"),
    ),
    act(
        "media.approve",
        "Say yes to reading pages, pictures and recordings that cost more than the limit.",
        "Read what waits for a yes",
        "Read them",
        _approve,
        source(needed=False),
        Take("most", "the most it may cost in dollars", NUMBER, needed=False, label="At most"),
        area=AREA,
        level=4,
        right=ADMIN,
        undo="No undo: what was read stays read",
        example="Start reading the waiting videos",
        covers=("POST /media/approve",),
        look=_waiting,
        cost="The cost on the card",
        schedulable=False,
    ),
    act(
        "media.retry",
        "Try a page document, picture or recording that could not be read once more.",
        "Read {document} again",
        "Read it",
        _retry,
        DOCUMENT,
        IN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="No undo: reading again changes nothing by itself",
        example="Try demo.mp4 again",
        covers=("POST /media/retry",),
    ),
    act(
        "media.mark_sponsor",
        "Mark part of a recording as a sponsor segment, so answers leave it out.",
        "Leave {start} to {end} of {document} out of answers",
        "Leave it out",
        _mark("ad", "{start} to {end} of {document} is left out of answers."),
        DOCUMENT,
        START,
        END,
        IN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Put it back",
        example="Leave 12:40 to 13:55 of podcast.mp3 out, it is an ad",
        covers=("POST /media/sponsors", "manage_media"),
        look=_span,
        returns=_swap("media.unmark_sponsor"),
        after="Nothing is deleted. It can still be played and found.",
    ),
    act(
        "media.unmark_sponsor",
        "Put a part of a recording that was marked as a sponsor segment back in answers.",
        "Put {start} to {end} of {document} back in answers",
        "Put it back",
        _mark("not_an_ad", "{start} to {end} of {document} is back in answers."),
        DOCUMENT,
        START,
        END,
        IN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Leave it out again",
        example="Put 12:40 to 13:55 of podcast.mp3 back in answers, it is not an ad",
        covers=(),
        look=_span,
        returns=_swap("media.mark_sponsor"),
    ),
    act(
        "media.source",
        "Say how the recordings of one source are read: whether it matters who speaks, and "
        "whether sponsor segments are looked for.",
        "Change how the recordings of {source} are read",
        "Change it",
        _source,
        source(),
        Take(
            "needs_speakers",
            "whether it matters who speaks",
            YES,
            needed=False,
            label="Who speaks matters",
        ),
        choice(
            "sponsors",
            "sponsor segments",
            "auto",
            "on",
            "off",
            needed=False,
            label="Look for sponsor segments",
        ),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Set the old choice",
        example="Set who speaks as important in interviews",
        covers=("PUT /media/sources/{source_name}",),
        returns=_source_back,
    ),
    act(
        "media.add_found",
        "Add videos that pheasant found in web pages.",
        "Add these found videos",
        "Add them",
        _found(False),
        ADDRESSES,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Remove them",
        example="Add the video found on the fire door page",
        covers=("POST /media/found",),
        look=_checked,
        cost="Speech and pictures, for each minute of a file that can be read",
        returns=back("media.remove_links", "addresses"),
    ),
    act(
        "media.dismiss_found",
        "Leave out videos that pheasant found in web pages.",
        "Leave these found videos out",
        "Leave them out",
        _found(True),
        ADDRESSES,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Add them by their address",
        example="Leave out the video found on the fire door page",
        covers=(),
        returns=back("media.add_links", "addresses"),
    ),
    act(
        "media.note",
        "Write a note at a time in an online video.",
        "Keep a note at {start} of {document}",
        "Keep it",
        _note,
        DOCUMENT,
        START,
        text("text", "the note", label="Note"),
        IN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Delete the note",
        example="At 2:10 of the launch video, note that the price is shown",
        covers=("POST /media/links/notes",),
        look=lambda _context, _kb, action: {"names": {"start": clock(action["start"])}},
        returns=lambda _context, kb_id, action: {
            "do": "media.drop_note",
            "knowledge_base": kb_id,
            "document": action["document"],
            "start": clock(action["start"]),
        },
    ),
    act(
        "media.drop_note",
        "Delete a note on an online video.",
        "Delete the note at {start} of {document}",
        "Delete it",
        _drop_note,
        DOCUMENT,
        START,
        IN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Write the note again",
        example="Delete the note at 2:10 of the launch video",
        covers=("DELETE /media/links/notes/{note_id}",),
        look=_note_seen,
    ),
    act(
        "media.google_notes",
        "Ask Google for timed notes on a public YouTube video, where an Admin allowed it.",
        "Let Google read {document}",
        "Ask Google",
        _google,
        DOCUMENT,
        IN,
        area=AREA,
        level=4,
        right=SOURCES,
        undo="Delete the notes",
        example="Make Google read the launch video",
        covers=("POST /media/links/google",),
        warn="Google reads the video, and its notes are marked as Google's.",
        cost="Google's price for the video's length",
    ),
)


def look(context: Any, kb_id: str, values: Values) -> dict[str, Any]:
    if named := values.get("document"):
        told = media_view.record(
            context, media_view.PlaceRequest(document=str(named), knowledge_base=kb_id), limit=40
        )
        return {
            "file": told["document"]["path"],
            "kind": told["kind"],
            "reading": told["reading"],
            "sponsors": [
                {**one, "start": clock(one["start_ms"]), "end": clock(one["end_ms"])}
                for one in told["sponsors"]
            ],
            "parts": [
                {"time": one.get("time") or one.get("page"), "text": one["text"][:400]}
                for one in told["units"]
            ],
            "pages": told.get("pages") or [],
        }
    if values.get("found"):
        told = media_links.found(context, kb_id)
        return {name: told[name][:25] for name in ("videos", "unreached")}
    told = media_work.status(context, kb_id, values.get("source"))
    kept = ("says", "read", "unreadable", "needs_approval", "waiting_dollars", "spent_dollars")
    return {**{name: told[name] for name in kept}, "files": told["files_not_read"][:40]}
