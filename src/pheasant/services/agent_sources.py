from __future__ import annotations

import json
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services.agent_act import (
    ADMIN,
    LIST,
    MAPPING,
    SOURCES,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    desk,
    pick,
    says_started,
    source,
    text,
)
from pheasant.services.errors import InvalidRequest

AREA, STEWARDS = "Sources", "Stewards"
EDITABLE = ("description", "include", "exclude", "max_depth", "repo", "chunking", "connector")
SHARE = ("yes", "no", "auto")


def _config(context: Any, name: str) -> dict[str, Any]:
    row = context.state.get_source(name)
    return json.loads(row["config_json"] or "{}") if row is not None else {}


def _edits(_context: Any, _kb: str, value: Any) -> dict[str, Any]:
    stray = sorted(set(value) - set(EDITABLE))
    if stray:
        raise InvalidRequest(
            f"A source's {', '.join(stray)} cannot be set here. Say {', '.join(EDITABLE)}."
        )
    return dict(value)


def _edit(context: Any, _kb: str, action: Values) -> str:
    desk(context).do("update_source", action["source"], action["changes"])
    return f"{local_name(action['source'])} is changed and is read again."


def _edit_back(context: Any, kb_id: str, action: Values) -> Values:
    was = _config(context, action["source"])
    old = {key: was.get(key) for key in action["changes"] if was.get(key) is not None}
    if not old:
        return {}
    return back("sources.edit", "source", changes=old)(context, kb_id, action)


def _sharing(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import portability

    given = {key: action[key] for key in ("pack", "serve") if key in action}
    if not given:
        raise InvalidRequest("Say pack or serve, with yes, no or auto.")
    portability.set_sharing(context, action["source"], knowledge_base=kb_id, **given)
    said = " and ".join(f"{key} is {value}" for key, value in given.items())
    return f"For {local_name(action['source'])}, {said}."


def _sharing_back(context: Any, kb_id: str, action: Values) -> Values:
    was = _config(context, action["source"]).get("sharing") or {}
    old = {key: str(was.get(key) or "auto") for key in ("pack", "serve") if key in action}
    return back("sources.sharing", "source", **old)(context, kb_id, action)


def _owner_back(context: Any, kb_id: str, action: Values) -> Values:
    from pheasant.registry import source_owners

    was = (source_owners.get(context.state, action["source"]) or {}).get("owner")
    return back("sources.set_owner", "source", owner=was)(context, kb_id, action) if was else {}


def _owner(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import team

    team.set_owner(context, action["source"], action["owner"], kb_id)
    return f"{action['owner']} owns {local_name(action['source'])}."


def _pages(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import source_urls

    add, remove = list(action.get("add") or []), list(action.get("remove") or [])
    if not add and not remove:
        raise InvalidRequest("Say which addresses to add or remove.")
    done = source_urls.edit_urls(
        context,
        source_urls.UrlEditRequest(action["source"], add, remove, kb_id, allow_private=False),
    )
    return (
        f"{local_name(action['source'])}: {len(done['added'])} added, "
        f"{len(done['removed'])} removed."
    )


def _pages_back(context: Any, kb_id: str, action: Values) -> Values:
    had = set(_config(context, action["source"]).get("urls") or ())
    add = [one for one in action.get("remove") or () if one in had]
    remove = [one for one in action.get("add") or () if one not in had]
    if not add and not remove:
        return {}
    given = {key: value for key, value in (("add", add), ("remove", remove)) if value}
    return back("sources.pages", "source", **given)(context, kb_id, action)


def _recheck(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import sync_ledger

    paths = list(action["pages"])
    sync_ledger.recheck(context, action["source"], paths, kb_id, action.get("when") or "now")
    when = "tonight" if action.get("when") == "tonight" else "now"
    return f"{len(paths)} pages are read again {when}."


def _past(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import web_history

    done = web_history.add_past_pages(
        context,
        web_history.PastPagesRequest(
            action["source"], action["as_of"], action.get("pages"), knowledge_base=kb_id
        ),
    )
    added = done.get("added")
    count = len(added) if isinstance(added, list) else int(added or 0)
    return f"{count} past pages of {local_name(action['source'])} are kept."


def _permissions(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import archive, team

    told = team.permission_refresh(context, action["source"], kb_id)
    archive._indexing(context).start_sync(told["source"])
    return f"Who may open the files of {local_name(action['source'])} is read again."


def _drop_sync(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import sync_pipelines

    sync_pipelines.delete(context, action["source"], "pipeline", kb_id)
    return f"{local_name(action['source'])} is no longer synced. Its documents stay."


def _restore_sync(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import sync_pipelines

    sync_pipelines.restore(context, action["source"], kb_id)
    return f"{local_name(action['source'])} is synced again."


def _export(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import export_jobs, source_export

    request = source_export.ExportRequest(
        action["source"], kb_id, action.get("format") or "zip", path_prefix=action.get("folder")
    )
    started = export_jobs.start_export(context, desk(context).jobs, request)
    return says_started(started, f"A copy of {local_name(action['source'])} is being made")


def _turn_off(context: Any, _kb: str, action: Values) -> str:
    desk(context).do("disable_source", action["source"])
    return f"{local_name(action['source'])} is off. Its documents stay."


def _turn_on(context: Any, _kb: str, action: Values) -> str:
    desk(context).do("update_source", action["source"], {"enabled": True})
    return f"{local_name(action['source'])} is on."


def _promote(context: Any, _kb: str, action: Values) -> str:
    desk(context).do("promote_source", action["source"], write=True)
    return f"{local_name(action['source'])} is written into the configuration file."


def _attach(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import pack_attach

    pack_attach.attach(
        context,
        pack_attach.AttachRequest(
            action["source"], urls=tuple(action["addresses"]), knowledge_base=kb_id
        ),
    )
    return f"{local_name(action['source'])} is read from its address again."


def _attach_yes(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_attach

    pack_attach.confirm(context, action["source"])
    return f"{local_name(action['source'])} may drop the documents that are gone at its address."


def _private(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import private_visibility as marks

    given = {"document": "document", "folder": "folder"}
    marks.set_visibility(
        context,
        marks.VisibilityRequest(
            target=given[action.get("what") or "document"],
            knowledge_base=kb_id,
            source=action["source"],
            path=action["path"],
            private=action["private"],
        ),
    )
    said = "only you can open" if action["private"] else "everyone here can open"
    return f"{action['path']} is something {said}."


def _suggested(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import stewardship

    rows = stewardship.list_suggestions(context, knowledge_base=kb_id)["suggestions"]
    held = pick(rows, value, "suggested steward", "steward", "id")
    return {"_settled": {"steward": held["steward"], "suggestion": held["id"]}}


def _steward(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import stewardship

    stewardship.decide(context, action["suggestion"], action["decision"], kb_id)
    said = "is now a steward" if action["decision"] == "confirm" else "is not a steward"
    return f"{action['steward']} {said}."


def _webset(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import exa_websets

    exa_websets.link(context, name=action["name"], webset_id=action["webset"], knowledge_base=kb_id)
    return f"{action['name']} follows the Webset."


_PAGE = Take("pages", "the pages or paths", LIST, label="Pages")

ACTIONS = (
    act(
        "sources.edit",
        "Change how a source is read: its description, which files count, or its branch.",
        "Change {source}",
        "Change it",
        _edit,
        source(),
        Take("changes", f"the changes ({', '.join(EDITABLE)})", MAPPING, find=_edits),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Set the old values",
        example="Change handbook so it only reads PDF files",
        covers=("PUT /sources/{source_id}",),
        after="It is read again",
        returns=_edit_back,
    ),
    act(
        "sources.sharing",
        "Say whether a source may leave in a pack or be served to another company.",
        "Change who may take {source} along",
        "Change it",
        _sharing,
        source(),
        choice("pack", "whether it may go in a pack", *SHARE, needed=False, label="In packs"),
        choice("serve", "whether it may be served", *SHARE, needed=False, label="Served"),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="Set the old answer; copies already sent stay out",
        example="Keep handbook out of packs",
        covers=("PUT /sources/{name}/sharing",),
        returns=_sharing_back,
    ),
    act(
        "sources.set_owner",
        "Say who owns a source.",
        "Make {owner} the owner of {source}",
        "Change the owner",
        _owner,
        source(),
        text("owner", "the person's email"),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="Set the old owner",
        example="Make ann@example.com the owner of handbook",
        covers=("PUT /sources/{name}/owner", "set_source_owner"),
        returns=_owner_back,
    ),
    act(
        "sources.pages",
        "Add or remove single addresses of a web source.",
        "Change the pages of {source}",
        "Change them",
        _pages,
        source(),
        Take("add", "addresses to add", LIST, needed=False, label="Add"),
        Take("remove", "addresses to remove", LIST, needed=False, label="Remove"),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Put the old list back",
        example="Take https://example.com/old out of example",
        covers=("POST /sources/{source_name}/urls", "edit_source_urls"),
        returns=_pages_back,
    ),
    act(
        "sources.recheck",
        "Read some pages of a web source again, now or tonight.",
        "Read pages of {source} again",
        "Read them",
        _recheck,
        source(),
        _PAGE,
        choice("when", "when", "now", "tonight", needed=False, label="When"),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="No undo: reading a page again changes nothing by itself",
        example="Read pricing.html of example again tonight",
        covers=(
            "POST /sync/pipelines/{source_name}/documents/recheck",
            "recheck_documents",
        ),
    ),
    act(
        "sources.past_pages",
        "Fetch how the pages of a web source looked on an earlier day.",
        "Fetch past pages of {source}",
        "Fetch them",
        _past,
        source(),
        text("as_of", "the day, as 2026-03-01", label="Day"),
        Take("pages", "pages, or all of them", LIST, needed=False, label="Pages"),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="No undo: past pages are only read for that day",
        example="Fetch how the pages of example looked on 1 March",
        covers=("POST /sources/{source_name}/past-pages", "add_past_pages"),
        warn="Exa charges for each page.",
        cost="Exa's price for each page",
    ),
    act(
        "sources.read_permissions",
        "Read again who may open the files of a Drive or SharePoint source.",
        "Read who may open the files of {source}",
        "Read it",
        _permissions,
        source(),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="No undo: it copies the sharing that Drive or SharePoint has now",
        example="Refresh the permissions of handbook",
        covers=("POST /sources/{name}/permissions/refresh", "refresh_source_permissions"),
    ),
    act(
        "sources.drop_sync",
        "Take away the sync of a source and keep its documents.",
        "Stop syncing {source} for good",
        "Take it away",
        _drop_sync,
        source(),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Give it its sync back",
        example="Take away the sync of handbook but keep the documents",
        covers=(
            "DELETE /sync/pipelines/{source_name}",
            "DELETE /sync/pipelines/{source_name}/schedule",
            "delete_sync_pipeline",
        ),
        after="The documents stay",
        returns=back("sources.restore_sync", "source"),
    ),
    act(
        "sources.restore_sync",
        "Give a source its sync back.",
        "Sync {source} again",
        "Sync it",
        _restore_sync,
        source(),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Take the sync away",
        example="Give handbook its sync back",
        covers=("POST /sync/pipelines/{source_name}/restore",),
        returns=back("sources.drop_sync", "source"),
    ),
    act(
        "sources.export",
        "Make one file with every document of a source, to download.",
        "Make a copy of {source} to download",
        "Make it",
        _export,
        source(),
        choice("format", "the kind of file", "zip", "jsonl", "parquet", needed=False),
        text("folder", "only this folder", needed=False),
        area=AREA,
        level=2,
        right=USE,
        undo="Clear the job",
        example="Export handbook as a zip",
        covers=("POST /sources/{source_name}/exports", "start_source_export"),
    ),
    act(
        "sources.turn_off",
        "Turn a source off without removing anything.",
        "Turn {source} off",
        "Turn it off",
        _turn_off,
        source(),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Turn it on",
        example="Turn handbook off",
        covers=("POST /sources/{source_id}/disable", "disable_source"),
        returns=back("sources.turn_on", "source"),
    ),
    act(
        "sources.turn_on",
        "Turn a source on again.",
        "Turn {source} on",
        "Turn it on",
        _turn_on,
        source(),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Turn it off",
        example="Turn handbook on",
        covers=(),
        returns=back("sources.turn_off", "source"),
    ),
    act(
        "sources.to_configuration",
        "Write a source into the configuration file, so a new installation has it too.",
        "Write {source} into the configuration file",
        "Write it",
        _promote,
        source(),
        area=AREA,
        level=4,
        right=ADMIN,
        undo="No undo: take it out of the file by hand",
        example="Write handbook into the configuration file",
        covers=("POST /sources/{source_id}/promote", "promote_runtime_source_to_config"),
        schedulable=False,
    ),
    act(
        "sources.attach",
        "Read a source that came in a pack from its own address again.",
        "Read {source} from its address",
        "Attach it",
        _attach,
        source(),
        Take("addresses", "the addresses", LIST, label="Addresses"),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Take the sync away",
        example="Attach handbook to https://example.com/docs",
        covers=("POST /sources/{name}/attach",),
        returns=back("sources.drop_sync", "source"),
    ),
    act(
        "sources.confirm_attached",
        "Let an attached source drop documents that are no longer at its address.",
        "Let {source} drop what is gone at its address",
        "Let it",
        _attach_yes,
        source(),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="No undo: open the pack again to have them back",
        example="Yes, handbook may drop what is gone",
        covers=("POST /sources/{name}/attach/confirm",),
        warn="Documents that are gone at the address leave this knowledge base.",
        schedulable=False,
    ),
    act(
        "sources.add_webset",
        "Follow an Exa Webset as a table.",
        "Follow a Webset as {name}",
        "Follow it",
        _webset,
        text("name", "a name for it"),
        text("webset", "the Webset's id"),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="Remove the source",
        example="Follow my Exa Webset ws_123 as suppliers",
        covers=("POST /sources/exa-websets", "link_exa_webset"),
        cost="Exa's price for the Webset",
    ),
    act(
        "documents.set_private",
        "Keep a document or folder to yourself, or open it to everyone here.",
        "Change who can open {path}",
        "Change it",
        _private,
        source(),
        text("path", "the document or folder"),
        choice("what", "which of the two", "document", "folder", needed=False),
        Take("private", "whether only you may open it", YES, label="Only you"),
        area="Documents",
        level=4,
        right=USE,
        undo="Set it back",
        example="Keep notes.md in handbook to myself",
        covers=("PATCH /documents/private", "set_visibility"),
        returns=lambda c, kb, a: back(
            "documents.set_private", "source", "path", "what", private=not a["private"]
        )(c, kb, a),
    ),
    act(
        "stewards.decide",
        "Accept or turn down a suggested steward.",
        "Decide on {steward} as a steward",
        "Decide",
        _steward,
        text("steward", "the suggested person", find=_suggested, holds=("suggestion",)),
        choice("decision", "confirm or dismiss", "confirm", "dismiss"),
        area=STEWARDS,
        level=4,
        right=SOURCES,
        undo="No undo: name another steward",
        example="Accept ann@example.com as the steward",
        covers=("POST /stewardship/suggestions/{suggestion_id}", "stewardship"),
        schedulable=False,
    ),
)
