from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.services.agent_act import (
    ADMIN,
    ANY,
    MAPPING,
    NUMBER,
    SETTINGS,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    choice,
    desk,
    on_desk,
    pick,
    shown,
    text,
    yes,
)
from pheasant.services.errors import InvalidRequest

SETTING, ACCESS, MODELS = "Settings", "Access", "Models"
BLANK = "built_in"


def _setting(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import admin_settings

    rows = [
        {**one, "plain": f"{one['page']} {one['label']}"}
        for one in admin_settings.everything(context)
    ]
    held = pick(rows, value, "setting", "label", "name", "plain")
    return {
        "_settled": {"setting": held["label"], "name": held["name"], "was": shown(held["value"])}
    }


def _worth(context: Any, _kb: str, value: Any) -> Any:
    if isinstance(value, str) and value.strip().lower() in ("default", "built in", BLANK, "reset"):
        return BLANK
    return value


def _as_kept(context: Any, name: str, value: Any) -> Any:
    from pheasant.services import admin_settings, setting_catalog

    held = next(one for one in admin_settings.everything(context) if one["name"] == name)
    if value == BLANK:
        return None
    if isinstance(held["value"], bool) or held["kind"] == setting_catalog.SWITCH:
        return yes(value, held["label"])
    if held["kind"] == setting_catalog.NUMBER and isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            raise InvalidRequest(f"{held['label']} takes a number.") from None
        return int(number) if number.is_integer() else number
    if isinstance(held["value"], (list, tuple)) and isinstance(value, str):
        return [one.strip() for one in value.split(",") if one.strip()]
    return value


def _set(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import admin_settings

    done = admin_settings.change(
        context, action["name"], _as_kept(context, action["name"], action["value"])
    )
    return f"{done['label']} is now {shown(done['value'])}."


def _set_back(context: Any, kb_id: str, action: Values) -> Values:
    from pheasant.services import admin_settings

    held = next(
        (one for one in admin_settings.everything(context) if one["name"] == action["name"]), None
    )
    if held is None:
        return {}
    old = held["value"] if held["changed"] and held["value"] is not None else BLANK
    return back("settings.change", "setting", "name", value=old)(context, kb_id, action)


def _lock(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import admin_settings

    done = admin_settings.change(context, action["name"], locked=action["locked"])
    said = "is locked for everyone" if action["locked"] else "can be changed by everyone again"
    return f"{done['label']} {said}."


def _section(context: Any, _kb: str, action: Values) -> str:
    done = desk(context).do("patch_section", action["section"], action["values"])
    later = " It counts after a restart." if done.get("restart_required") else ""
    return f"The {action['section']} part of the configuration is changed.{later}"


def _named(context: Any, _kb: str, action: Values) -> str:
    given = {key: action[key] for key in ("name", "description") if key in action}
    if not given:
        raise InvalidRequest("Say a name or a description.")
    done = desk(context).do("update_identity", **given)
    later = " The name counts after a restart and a full sync." if done.get("rename") else ""
    return f"It is changed.{later}"


def _clear_reuse(context: Any, kb_id: str, _action: Values) -> str:
    from pheasant.services import answer_reuse

    answer_reuse.clear(context, kb_id)
    return "Kept answers are cleared. The next questions are answered afresh."


def _grant(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import access

    access.grant_access(
        context,
        access.GrantRequest(
            action["role"].capitalize(),
            email=action["person"],
            organization=action.get("organization"),
        ),
    )
    return f"{action['person']} is {action['role'].capitalize()} here now."


def _held_grant(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import access

    rows = access.list_access(context)["people"]
    held = pick(rows, value, "person", "email", "display_name", "id")
    return {
        "_settled": {
            "person": held["email"] or held["display_name"] or held["id"],
            "id": held["id"],
            "role": str(held["role"]),
        }
    }


def _revoke(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import access

    held = action.get("id") or _held_grant(context, _kb, action["person"])["_settled"]["id"]
    access.revoke_access(context, grant_id=held)
    return f"{action['person']} has no access here any more."


def _grant_back(context: Any, kb_id: str, action: Values) -> Values:
    from pheasant.services import access

    said = str(action["person"]).lower()
    held = next(
        (one for one in access.list_access(context)["people"] if one["email"] == said), None
    )
    if held is not None:
        role = str(held["role"]).lower()
        return back("access.give", "person", role=role)(context, kb_id, action)
    return back("access.take", "person")(context, kb_id, action)


def _organization(on: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import access

        if on:
            access.connect_organization(
                context,
                access.OrganizationRequest(action["tenant"], name=action.get("name")),
            )
            return "People of that organization can sign in once they are given access."
        access.disconnect_organization(context, action["tenant"])
        return "People of that organization can no longer sign in."

    return run


def _person(on: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import offboarding

        if on:
            offboarding.enable_person(context, person=action["person"])
            return f"{action['person']} can sign in again."
        offboarding.disable_person(context, person=action["person"])
        return f"{action['person']} is locked out. Their sessions and keys have ended."

    return run


def _connection(what: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import connections

        if what == "check":
            told = connections.check(context, action["name"])
            good = told.get("ok", told.get("status") in ("ok", "healthy", "connected"))
            return f"{action['name']} {'works' if good else 'does not work'}."
        connections.remove(context, action["name"])
        return f"The connection {action['name']} is removed."

    return run


def _prices(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import model_prices

    given = {
        key: float(action[key]) for key in ("input", "output", "cached_input") if key in action
    }
    model_prices.update(context, {"prices": {action["model"]: given or None}})
    return f"The price of {action['model']} is {'set' if given else 'back to the stated one'}."


def _embedding(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import models

    models.select_embedding(context, action["model"])
    return f"{action['model']} is used once every passage is read with it."


def _routing(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import model_routing

    model_routing.save(context, action["policy"])
    return "Questions are shared between the models that way."


def _default(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import default_kb

    default_kb.set_default(context, default_kb.DefaultRequest(knowledge_base=action["name"]))
    return f"{action['name']} opens first for you."


def _directory(context: Any, _kb: str, _action: Values) -> str:
    from pheasant.security import idp

    try:
        idp.run_idp_sync(context.config, context.state)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    return "People and groups are read from the directory again."


_ROLE = choice("role", "the role", "reader", "contributor", "admin", label="Role")

ACTIONS = (
    act(
        "settings.change",
        "Change one setting of this app, such as web search, spending limits, saved reports, the "
        "content guard, agents, schedules or the default models. Say default to put it back.",
        "Change {setting}",
        "Change it",
        _set,
        text("setting", "the setting as it is called", find=_setting, holds=("name", "was")),
        Take("value", "the new value", ANY, find=_worth, label="New value"),
        area=SETTING,
        level=4,
        right=SETTINGS,
        undo="Set the old value",
        example="Set the monthly spend limit to 200",
        covers=(
            "PUT /admin/settings",
            "PUT /agent/settings",
            "PUT /artifacts/settings",
            "PUT /assistant/reuse/settings",
            "PUT /guard/policy",
            "PUT /live-sources/settings",
            "PUT /media/settings",
            "PUT /models/defaults",
            "PUT /region/controls",
            "PUT /research/settings",
            "PUT /research/workspace",
            "PUT /sync/pipelines/defaults",
            "PUT /access/sessions",
            "admin_settings",
            "configure_artifacts",
            "configure_web_research",
            "configure_web_search",
            "configure_answer_reuse",
            "set_guard_policy",
            "set_region_controls",
            "set_default_models",
        ),
        returns=_set_back,
    ),
    act(
        "settings.lock",
        "Lock what an agent session starts with, so nobody can change it, or unlock it.",
        "Lock or unlock {setting}",
        "Do it",
        _lock,
        text("setting", "the setting", find=_setting, holds=("name", "was")),
        Take("locked", "whether it is locked", YES, label="Locked"),
        area=SETTING,
        level=4,
        right=ADMIN,
        undo="Set it back",
        example="Lock web search in agent sessions",
        covers=("PUT /agent/session-settings",),
        returns=lambda c, kb, a: back("settings.lock", "setting", "name", locked=not a["locked"])(
            c, kb, a
        ),
        whole=True,
    ),
    act(
        "settings.section",
        "Change part of the configuration file. Use settings.change for anything on its list.",
        "Change the {section} part of the configuration",
        "Change it",
        _section,
        text("section", "the part's name"),
        Take("values", "the values", MAPPING),
        area=SETTING,
        level=4,
        right=SETTINGS,
        undo="Set the old values",
        example="Set max_results to 20 in the search part of the configuration",
        covers=("PATCH /config/section/{section}", "PUT /config"),
        warn="A wrong value here can stop the app from starting.",
        whole=True,
        schedulable=False,
    ),
    act(
        "settings.identity",
        "Change the name or description of the first knowledge base of this installation.",
        "Change what this installation is called",
        "Change it",
        _named,
        text("name", "the new name", needed=False),
        text("description", "the new description", needed=False),
        area=SETTING,
        level=4,
        right=ADMIN,
        undo="Set the old name",
        example="Call this installation Acme knowledge",
        covers=("PUT /knowledge-base",),
        warn="A new name needs a restart and a full sync before anything is found.",
        whole=True,
        schedulable=False,
    ),
    act(
        "settings.answers",
        "Change how answers search: passages read, results for each search, rounds.",
        "Change how answers search",
        "Change it",
        on_desk("answering", "Answers search that way now.", "values"),
        Take("values", "the values", MAPPING),
        area=SETTING,
        level=4,
        right=SETTINGS,
        undo="Set the old values",
        example="Let answers read 20 passages",
        covers=("PUT /assistant/retrieval",),
        whole=True,
    ),
    act(
        "settings.embeddings",
        "Turn search by meaning on or off, or change its model.",
        "Change search by meaning",
        "Change it",
        on_desk("embeddings", "Search by meaning is changed.", "values"),
        Take("values", "the values, such as enabled, provider and model", MAPPING),
        area=SETTING,
        level=4,
        right=ADMIN,
        undo="Set the old values; the passages must be read again",
        example="Turn search by meaning on",
        covers=("PUT /search/embeddings",),
        warn="Another model means every passage is read again, which costs money.",
        cost="The embedding price of every passage",
        whole=True,
        schedulable=False,
    ),
    act(
        "settings.rebuild_meaning",
        "Read every passage again for search by meaning.",
        "Read every passage again for search by meaning",
        "Start",
        on_desk("rebuild_vectors", "Every passage is read again."),
        area=SETTING,
        level=4,
        right=ADMIN,
        undo="No undo: the result is the same index, made afresh",
        example="Rebuild the embeddings",
        covers=("POST /search/embeddings/reindex",),
        cost="The embedding price of every passage",
        warn="It costs the embedding price of every passage.",
        whole=True,
        schedulable=False,
    ),
    act(
        "settings.clear_kept_answers",
        "Forget kept answers, so questions are answered afresh.",
        "Clear kept answers",
        "Clear them",
        _clear_reuse,
        area=SETTING,
        level=3,
        right=ADMIN,
        undo="No undo: they fill again as people ask",
        example="Clear the kept answers",
        covers=("DELETE /assistant/reuse",),
    ),
    act(
        "access.give",
        "Give a person a role here, or change it.",
        "Give {person} access",
        "Give access",
        _grant,
        text("person", "the person's email"),
        _ROLE,
        text("organization", "their organization, when it is another one", needed=False),
        area=ACCESS,
        level=4,
        right=SETTINGS,
        undo="Take it away or set the old role",
        example="Make ann@example.com a Reader",
        covers=("POST /access/grants", "grant_access"),
        returns=_grant_back,
        whole=True,
    ),
    act(
        "access.take",
        "Take a person's access away.",
        "Take {person}'s access away",
        "Take it away",
        _revoke,
        text("person", "the person", find=_held_grant, holds=("id", "role")),
        area=ACCESS,
        level=4,
        right=SETTINGS,
        undo="Give it back",
        example="Take away the access of ann@example.com",
        covers=("DELETE /access/grants/{grant_id}", "revoke_access"),
        returns=lambda c, kb, a: back("access.give", "person", role=str(a["role"]).lower())(
            c, kb, a
        ),
        whole=True,
    ),
    act(
        "access.lock_out",
        "Lock a person out at once and end their sessions and keys.",
        "Lock {person} out",
        "Lock them out",
        _person(False),
        text("person", "the person's email"),
        area=ACCESS,
        level=4,
        right=ADMIN,
        undo="Let them in again; their old keys stay ended",
        example="Lock out ann@example.com",
        covers=("POST /access/disabled", "offboarding"),
        returns=back("access.let_in", "person"),
        warn="Their keys and sessions end now.",
        whole=True,
    ),
    act(
        "access.let_in",
        "Let a locked-out person sign in again.",
        "Let {person} in again",
        "Let them in",
        _person(True),
        text("person", "the person's email"),
        area=ACCESS,
        level=4,
        right=ADMIN,
        undo="Lock them out",
        example="Let ann@example.com sign in again",
        covers=("DELETE /access/disabled/{person}",),
        returns=back("access.lock_out", "person"),
        whole=True,
    ),
    act(
        "access.connect_organization",
        "Let people of another organization sign in.",
        "Let another organization sign in",
        "Connect it",
        _organization(True),
        text("tenant", "its Entra tenant id"),
        text("name", "its name", needed=False),
        area=ACCESS,
        level=4,
        right=ADMIN,
        undo="Disconnect it",
        example="Connect the organization Acme, tenant 0000",
        covers=("POST /access/organizations", "connect_organization"),
        returns=back("access.disconnect_organization", "tenant"),
        whole=True,
        schedulable=False,
    ),
    act(
        "access.disconnect_organization",
        "Stop people of another organization from signing in.",
        "Disconnect an organization",
        "Disconnect it",
        _organization(False),
        text("tenant", "its Entra tenant id"),
        area=ACCESS,
        level=4,
        right=ADMIN,
        undo="Connect it again",
        example="Disconnect the organization with tenant 0000",
        covers=("DELETE /access/organizations/{tenant_id}", "disconnect_organization"),
        returns=back("access.connect_organization", "tenant"),
        whole=True,
        schedulable=False,
    ),
    act(
        "access.read_directory",
        "Read people and groups from the directory again.",
        "Read the directory again",
        "Read it",
        _directory,
        area=ACCESS,
        level=3,
        right=ADMIN,
        undo="No undo: it copies what the directory has",
        example="Sync the identity directory",
        covers=("POST /security/idp/sync",),
        whole=True,
    ),
    act(
        "connections.check",
        "Check whether a connected account still works.",
        "Check {name}",
        "Check it",
        _connection("check"),
        text("name", "the connection"),
        area=ACCESS,
        level=2,
        right=ADMIN,
        undo="Nothing to undo",
        example="Check the Google Drive connection",
        covers=("POST /connections/{name}/test", "test_connection"),
        whole=True,
    ),
    act(
        "connections.remove",
        "Remove a connected account.",
        "Remove the connection {name}",
        "Remove it",
        _connection("remove"),
        text("name", "the connection"),
        area=ACCESS,
        level=5,
        right=ADMIN,
        undo="No undo: connect the account again",
        example="Remove the Google Drive connection",
        covers=("DELETE /connections/{name}", "remove_connection"),
        whole=True,
        schedulable=False,
    ),
    act(
        "models.price",
        "Say what a model costs, in dollars for a million tokens.",
        "Set the price of {model}",
        "Set it",
        _prices,
        text("model", "the model's id"),
        Take("input", "the input price", NUMBER, needed=False),
        Take("output", "the output price", NUMBER, needed=False),
        Take("cached_input", "the cached input price", NUMBER, needed=False),
        area=MODELS,
        level=4,
        right=ADMIN,
        undo="Set the old price; past costs stay as they were counted",
        example="Set the price of gpt-6-luna to 0.25 in and 2 out",
        covers=("PUT /models/prices", "set_model_prices"),
        warn="Spending limits count with this price from now on.",
        whole=True,
        schedulable=False,
    ),
    act(
        "models.embedding",
        "Choose the model for search by meaning.",
        "Search by meaning with {model}",
        "Choose it",
        _embedding,
        text("model", "the model's id"),
        area=MODELS,
        level=4,
        right=ADMIN,
        undo="Choose the old one; its index is kept for three days",
        example="Use text-embedding-3-large for search by meaning",
        covers=("PUT /models/embedding", "select_embedding_model"),
        cost="The embedding price of every passage",
        warn="Every passage is read again, which costs money.",
        whole=True,
        schedulable=False,
    ),
    act(
        "models.sharing",
        "Say how questions are shared between models.",
        "Change how questions are shared between models",
        "Change it",
        _routing,
        Take("policy", "the policy", MAPPING),
        area=MODELS,
        level=4,
        right=SETTINGS,
        undo="Set the old policy",
        example="Send short questions to the small model",
        covers=("PUT /models/routing", "configure_model_routing"),
        whole=True,
        schedulable=False,
    ),
    act(
        "bases.open_first",
        "Say which knowledge base opens first for the person.",
        "Open {name} first",
        "Set it",
        _default,
        text("name", "the knowledge base"),
        area="Knowledge bases",
        level=3,
        right=USE,
        undo="Say another one",
        example="Open Handbook first",
        covers=("PUT /me/default-knowledge-base", "default_knowledge_base"),
        whole=True,
    ),
)
