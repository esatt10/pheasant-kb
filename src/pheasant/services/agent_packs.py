from __future__ import annotations

from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services.agent_act import (
    ADMIN,
    LIST,
    NUMBER,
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

PACKS, SERVED = "Packs", "Shared with other companies"


def _signer(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import pack_trust

    held = pick(pack_trust.signers(context)["signers"], value, "signer", "publisher", "fingerprint")
    named = held["publisher"] or held["fingerprint"]
    return {"_settled": {"signer": named, "fingerprint": held["fingerprint"]}}


def _trust(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_trust

    pack_trust.trust_signer(context, action["pack"], action["fingerprint"])
    return "Packs from that signer open without asking again."


def _forget(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_trust

    pack_trust.forget_signer(context, action["fingerprint"])
    return f"{action['signer']} is no longer trusted. Packs already open stay open."


def _asked(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import pack_approvals

    rows = pack_approvals.listing(context)["to_decide"]
    named = [{**one, "local": local_name(one["source"])} for one in rows]
    held = pick(named, value, "request", "local", "source", "requested_by")
    return {"_settled": {"request": held["source"], "audience": held["audience"]}}


def _decide(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_approvals

    pack_approvals.decide(context, action["request"], action["audience"], action["agree"])
    said = "may leave in that pack" if action["agree"] else "stays here"
    return f"{local_name(action['request'])} {said}."


def _serving(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import served_grants

    rows = served_grants.requests(context)["to_decide"]
    named = [{**one, "local": local_name(one["source"])} for one in rows]
    held = pick(named, value, "request", "local", "source", "company")
    return {
        "_settled": {
            "request": held["source"],
            "grant": held["grant"],
            "company": held["company"],
        }
    }


def _serve(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import served_grants

    served_grants.decide(context, action["grant"], action["request"], action["agree"])
    said = "may ask" if action["agree"] else "may not ask"
    return f"{action['company']} {said} {local_name(action['request'])}."


def _export(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import packs

    request = packs.ExportRequest(
        knowledge_base=kb_id,
        recipients=list(action.get("recipients") or []),
        description=action.get("description"),
    )
    started = packs.start_export(context, desk(context).jobs, request)
    return says_started(started, f"A pack of {kb_id} is being made")


def _ask_owners(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import packs

    recipients = list(action.get("recipients") or [])
    packs.ask_owners(context, packs.ExportRequest(knowledge_base=kb_id, recipients=recipients))
    return "The owners of the sources that need a yes are asked."


def _file(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import packs

    held = pick(packs.versions(context, kb_id)["packs"], value, "pack file", "name", "digest")
    return {"_settled": {"file": held["name"], "digest": held["digest"]}}


def _delete(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import packs

    packs.delete(context, kb_id, action["digest"])
    return f"The pack file {action['file']} is deleted. Copies people have stay with them."


def _open(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_open

    request = pack_open.OpenRequest(
        action["pack"], name=action.get("name"), mode=action.get("mode") or "copy"
    )
    started = pack_open.open_pack(context, desk(context).jobs, request)
    return says_started(started, "The pack is being opened")


def _version(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import pack_versions

    number = action.get("version")
    given = {"version": int(number)} if number is not None else {}
    pack_versions.act(context, desk(context).jobs, kb_id, action["what"], **given)
    said = {
        "check": "A newer version is looked for.",
        "update": "It moves to the newer version.",
        "rollback": "It goes back to the version before.",
        "keep_note": "The note is kept.",
    }
    return said[action["what"]]


def _updates(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import pack_versions

    pack_versions.settings(context, kb_id, updates=action["updates"])
    return (
        "New versions are taken by themselves."
        if action["updates"] == "auto"
        else "New versions wait for you."
    )


def _publish(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import pack_versions

    given = {"description": action["description"]} if action.get("description") else {}
    told = pack_versions.publish(context, desk(context).jobs, kb_id, confirm=True, **given)
    return says_started(told, f"A new version of {kb_id} is being published")


def _redact(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import pack_versions

    pack_versions.redact(
        context, kb_id, action["source"], list(action["documents"]), action.get("reason") or ""
    )
    return "Those documents are taken out of every version, here and for everyone who follows it."


def _rotate(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import pack_keys

    pack_keys.rotate(context, withdraw=bool(action.get("withdraw")))
    return "Packs are signed with a new key from now on."


def _grant(context: Any, kb_id: str, value: Any) -> dict[str, Any]:
    from pheasant.services import served_grants

    rows = []
    for one in served_grants.listing(context, kb_id)["grants"]:
        named = one.get("company") or one.get("company_name") or one.get("person") or ""
        rows.append({**one, "named": named, "id": one.get("id") or one.get("grant_id")})
    held = pick(rows, value, "sharing", "named", "id")
    return {"_settled": {"company": held["named"] or str(value), "grant": held["id"]}}


def _limit(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import served_grants

    given = {
        key: action[key] for key in ("per_minute", "ends_at") if action.get(key) not in (None, "")
    }
    if not given:
        raise InvalidRequest("Say how many questions a minute, or the day it ends.")
    if "per_minute" in given:
        given["per_minute"] = int(given["per_minute"])
    served_grants.change(context, kb_id, action["grant"], served_grants.GrantRequest(**given))
    return f"What {action['company']} may ask is changed."


def _end(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import served_grants

    served_grants.end(context, kb_id, action["grant"])
    return f"{action['company']} can no longer ask {kb_id}."


def _link(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import served_links

    given = {key: action[key] for key in ("in_workspace_search", "keep_words") if key in action}
    if not given:
        raise InvalidRequest("Say whether workspace searches ask it, or whether words are kept.")
    served_links.change(context, action["name"], **given)
    return f"{action['name']} is changed."


def _leave(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import served_links

    served_links.leave(context, action["name"])
    return f"{action['name']} is no longer asked."


_TO = Take("recipients", "the public keys it is locked to", LIST, needed=False, label="For")

ACTIONS = (
    act(
        "packs.trust_signer",
        "Trust whoever signed a pack, so it can be opened.",
        "Trust the signer of a pack",
        "Trust them",
        _trust,
        text("pack", "the pack"),
        text("fingerprint", "the signer's fingerprint, as shown on the pack"),
        area=PACKS,
        level=4,
        right=ADMIN,
        undo="Forget the signer",
        example="Trust the signer of that pack",
        covers=("POST /knowledge-bases/packs/signers",),
        whole=True,
        schedulable=False,
    ),
    act(
        "packs.forget_signer",
        "Stop trusting a signer.",
        "Stop trusting {signer}",
        "Stop trusting",
        _forget,
        text("signer", "the signer", find=_signer, holds=("fingerprint",)),
        area=PACKS,
        level=4,
        right=ADMIN,
        undo="Trust them again from a pack they signed",
        example="Forget the pack signer Acme",
        covers=("DELETE /knowledge-bases/packs/signers/{fingerprint}",),
        whole=True,
    ),
    act(
        "packs.decide",
        "Answer a request to let one of your sources leave in a pack.",
        "Decide whether {request} may leave",
        "Answer",
        _decide,
        text("request", "which source", find=_asked, holds=("audience",)),
        Take("agree", "whether it may leave", YES, label="May leave"),
        area=PACKS,
        level=4,
        right=USE,
        undo="Answer the other way before the pack is made",
        example="Yes, handbook may go into that pack",
        covers=("POST /knowledge-bases/packs/requests",),
        whole=True,
        schedulable=False,
    ),
    act(
        "packs.export",
        "Make one signed file of a knowledge base.",
        "Make a pack of this knowledge base",
        "Make it",
        _export,
        _TO,
        text("description", "what is in it", needed=False),
        area=PACKS,
        level=4,
        right=USE,
        undo="Delete the pack file",
        example="Make a pack of Handbook",
        covers=("POST /knowledge-bases/{kb_id}/packs", "export_knowledge_base_pack"),
        warn="Whoever has the file can read what is in it.",
    ),
    act(
        "packs.ask_owners",
        "Ask the owners of sources that need a yes before they go into a pack.",
        "Ask the owners",
        "Ask them",
        _ask_owners,
        _TO,
        area=PACKS,
        level=4,
        right=USE,
        undo="No undo: they have been asked",
        example="Ask the owners whether their sources may go into the pack",
        covers=("POST /knowledge-bases/{kb_id}/packs/requests",),
    ),
    act(
        "packs.delete_file",
        "Delete a pack file that was made here.",
        "Delete the pack file {file}",
        "Delete it",
        _delete,
        text("file", "the pack file", find=_file, holds=("digest",)),
        area=PACKS,
        level=5,
        right=USE,
        undo="No undo: make the pack again",
        example="Delete the pack file handbook",
        covers=("DELETE /knowledge-bases/{kb_id}/packs/{digest}",),
    ),
    act(
        "packs.open",
        "Open a pack that was uploaded, as a copy or as one that follows its publisher.",
        "Open a pack",
        "Open it",
        _open,
        text("pack", "the uploaded pack"),
        text("name", "a name for it", needed=False),
        choice("mode", "copy, mount or subscribe", "copy", "mount", "subscribe", needed=False),
        area=PACKS,
        level=4,
        right=SOURCES,
        undo="Remove the knowledge base",
        example="Open that pack as Partner docs",
        covers=("POST /knowledge-bases/packs/open",),
        whole=True,
        schedulable=False,
    ),
    act(
        "packs.version",
        "Look for a newer version of a followed pack, move to it, or go back.",
        "Change the version of this knowledge base",
        "Do it",
        _version,
        choice("what", "check, update or rollback", "check", "update", "rollback"),
        Take("version", "which version", NUMBER, needed=False),
        area=PACKS,
        level=3,
        right=SOURCES,
        undo="Go back a version",
        example="Update Partner docs to the newest version",
        covers=("POST /knowledge-bases/{kb_id}/versions",),
        returns=lambda c, kb, a: (
            back("packs.version", what="rollback")(c, kb, a) if a["what"] == "update" else {}
        ),
    ),
    act(
        "packs.updates",
        "Say whether new versions of a followed pack are taken by themselves.",
        "Change how updates arrive",
        "Change it",
        _updates,
        choice("updates", "auto or manual", "auto", "manual"),
        area=PACKS,
        level=3,
        right=SOURCES,
        undo="Set it back",
        example="Let Partner docs update by itself",
        covers=("PATCH /knowledge-bases/{kb_id}/versions",),
        returns=lambda c, kb, a: back(
            "packs.updates", updates="manual" if a["updates"] == "auto" else "auto"
        )(c, kb, a),
    ),
    act(
        "packs.publish",
        "Publish a new version for everyone who follows a knowledge base.",
        "Publish a new version",
        "Publish it",
        _publish,
        text("description", "what changed", needed=False),
        area=PACKS,
        level=4,
        right=USE,
        undo="Publish another version; followers keep the ones they have",
        example="Publish a new version of Handbook",
        covers=("POST /knowledge-bases/{kb_id}/publish",),
        warn="Everyone who follows it gets this version.",
    ),
    act(
        "packs.redact",
        "Take documents out of every published version.",
        "Take documents out of every version",
        "Take them out",
        _redact,
        source(),
        Take("documents", "the documents", LIST, label="Documents"),
        text("reason", "why", needed=False),
        area=PACKS,
        level=5,
        right=SOURCES,
        undo="No undo: followers lose them too",
        example="Redact prices.pdf from every version of Handbook",
        covers=("POST /knowledge-bases/{kb_id}/redact",),
        warn="It reaches everyone who follows this knowledge base and cannot be taken back.",
    ),
    act(
        "packs.new_key",
        "Sign packs with a new key.",
        "Sign packs with a new key",
        "Change the key",
        _rotate,
        Take("withdraw", "whether the old key is withdrawn", YES, needed=False),
        area=PACKS,
        level=4,
        right=ADMIN,
        undo="No undo: change the key again",
        example="Sign packs with a new key",
        covers=("POST /knowledge-bases/packs/keys/rotate",),
        warn="If you withdraw the old key, people must trust the new one.",
        whole=True,
        schedulable=False,
    ),
    act(
        "serving.decide",
        "Answer a request to let another company ask one of your sources.",
        "Decide whether {company} may ask {request}",
        "Answer",
        _serve,
        text("request", "which source", find=_serving, holds=("grant", "company")),
        Take("agree", "whether they may ask it", YES, label="May ask"),
        area=SERVED,
        level=4,
        right=USE,
        undo="End the sharing",
        example="Yes, Acme may ask handbook",
        covers=("POST /knowledge-bases/grants/requests",),
        whole=True,
        schedulable=False,
    ),
    act(
        "serving.limit",
        "Change how much another company may ask, or the day it ends.",
        "Change what {company} may ask",
        "Change it",
        _limit,
        text("company", "which company", find=_grant, holds=("grant",)),
        Take("per_minute", "questions a minute", NUMBER, needed=False),
        text("ends_at", "the day it ends", needed=False),
        area=SERVED,
        level=4,
        right=USE,
        undo="Set the old limit",
        example="Let Acme ask 10 questions a minute",
        covers=("PATCH /knowledge-bases/{kb_id}/grants/{grant_id}",),
    ),
    act(
        "serving.end",
        "Stop another company from asking a knowledge base.",
        "Stop {company} from asking",
        "Stop it",
        _end,
        text("company", "which company", find=_grant, holds=("grant",)),
        area=SERVED,
        level=4,
        right=USE,
        undo="No undo: invite them again",
        example="Stop Acme from asking Handbook",
        covers=("DELETE /knowledge-bases/{kb_id}/grants/{grant_id}",),
    ),
    act(
        "serving.link",
        "Change how a knowledge base of another company is asked from here.",
        "Change {name}",
        "Change it",
        _link,
        text("name", "its name here"),
        Take("in_workspace_search", "whether workspace searches ask it", YES, needed=False),
        Take("keep_words", "whether its words are kept", YES, needed=False),
        area=SERVED,
        level=3,
        right=USE,
        undo="Set it back",
        example="Leave partner-docs out of workspace searches",
        covers=("PATCH /knowledge-bases/{kb_id}/served",),
        whole=True,
    ),
    act(
        "serving.leave",
        "Stop asking a knowledge base of another company.",
        "Stop asking {name}",
        "Stop asking",
        _leave,
        text("name", "its name here"),
        area=SERVED,
        level=4,
        right=USE,
        undo="No undo: they must invite you again",
        example="Leave partner-docs",
        covers=("DELETE /knowledge-bases/{kb_id}/served",),
        whole=True,
    ),
)
