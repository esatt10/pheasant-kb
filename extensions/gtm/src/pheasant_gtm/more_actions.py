from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pheasant.registry.kb_names import local_name
from pheasant.services.agent_act import (
    ANY,
    ARTIFACTS,
    MAPPING,
    SOURCE,
    SOURCES,
    YES,
    Take,
    Values,
    act,
    back,
    says_started,
    text,
)
from pheasant.services.errors import InvalidRequest
from pheasant_gtm import briefing, catalog, catalog_service, collection_service, corrections
from pheasant_gtm import run_service as gtm
from pheasant_gtm.followed import follow, of_run

AREA = "Companies"
PAID = "Research reads public web pages and uses paid models."
COST = "The company's research, within the spend limit"


def _company(context: Any, kb_id: str, said: Any) -> dict[str, Any]:
    held = [
        (source, path.partition("/")[0])
        for source, path in corrections.find(context, kb_id, str(said))
    ]
    if not held:
        raise InvalidRequest(f"I found no company called “{said}” in a catalog here.")
    if len(held) > 1:
        listed = ", ".join(f"{company} in {local_name(source)}" for source, company in held[:5])
        raise InvalidRequest(f"“{said}” could be {listed}. Say which one.")
    [(source, company)] = held
    return {"_settled": {"company": company, "source": source}}


def _on(action: Values) -> tuple[str, str]:
    return local_name(str(action["source"])), str(action["company"])


def _field(change: Any, says: str) -> Any:
    def run(context: Any, kb_id: str, action: Values) -> str:
        source, company = _on(action)
        catalog_service.set_field_overrides(
            context, source, company, {str(action["field"]): change(action)}, kb_id
        )
        return says.format(field=action["field"], company=company)

    return run


def _brief(context: Any, _kb: str, action: Values) -> str:
    source, company = _on(action)
    told = briefing.start(context, source, company, briefing.BriefingRequest(skip_questions=True))
    return says_started(told, f"A brief on {company} is being written")


def _stop(context: Any, kb_id: str, action: Values) -> str:
    catalog_service.stop(context, local_name(str(action["source"])), kb_id)
    return "Waiting companies are skipped and the one being researched stops at its next step."


def _sync(context: Any, kb_id: str, action: Values) -> str:
    collection_service.refresh(context, local_name(str(action["source"])), kb_id)
    return f"{local_name(str(action['source']))} is being read again."


def _start(context: Any, _kb: str, action: Values) -> dict[str, Any]:
    given = {key: action[key] for key in ("company", "website") if action.get(key)}
    if not given:
        raise InvalidRequest("Say the company’s name or website.")
    if "website" in given and "://" not in given["website"]:
        given["website"] = f"https://{given['website']}"
    try:
        request = catalog.Request(**given)
    except ValueError as error:
        raise InvalidRequest(f"That company cannot be researched: {error}") from error
    told = gtm.operation(context, None, gtm.start, request, config=context.config)
    says = f"Research run {told['run_id']} has started. Follow it on the GTM page."
    return of_run(told["run_id"], says)


def _step(context: Any, _kb: str, action: Values) -> str:
    gtm.operation(context, None, gtm.step, action["run"], config=context.config)
    return f"Run {action['run']} took one more step."


def _control(context: Any, _kb: str, action: Values) -> str:
    paused = bool(action["paused"])
    gtm.operation(context, None, gtm.control, action["run"], catalog.RunControl(paused=paused))
    return f"Run {action['run']} is {'paused' if paused else 'going on'}."


def _review(context: Any, _kb: str, action: Values) -> str:
    given: Mapping[str, Any] = action["observations"]
    try:
        request = catalog.ReviewRequest(observations=list(given.get("observations") or ()))
    except ValueError as error:
        raise InvalidRequest(f"That review cannot be read: {error}") from error
    if not request.observations:
        raise InvalidRequest("Say what the review found.")
    gtm.operation(
        context,
        None,
        gtm.apply_review,
        action["run"],
        request.model_dump(mode="json")["observations"],
    )
    return f"The review of run {action['run']} is kept."


_COMPANY = text("company", "the company", find=_company, holds=("source",))
_FIELD = text("field", "which field, such as employees or headquarters")
_CATALOG = Take("source", "the catalog", SOURCE, label="Catalog")
_RUN = text("run", "the run's id")
_ONE = "/gtm/catalogs/{source_name}/companies/{company_id}"

MORE = (
    act(
        "write_brief",
        "Write a brief on a company from its own research.",
        "Write a brief on {company}",
        "Write it",
        _brief,
        _COMPANY,
        area=AREA,
        level=3,
        right=ARTIFACTS,
        undo="Delete the draft",
        example="Write a brief on Acme",
        covers=(f"POST {_ONE}/draft",),
        cost="One written draft, within the spend limit",
    ),
    act(
        "correct_field",
        "Set a value of a company by hand.",
        "Set {field} of {company}",
        "Set it",
        _field(lambda action: {"value": action["value"]}, "{field} of {company} is set by hand."),
        _COMPANY,
        _FIELD,
        Take("value", "the right value", ANY, label="Value"),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Use the researched value again",
        example="Set the employees of Acme to 1200",
        covers=(f"PUT {_ONE}/fields/{{field}}",),
        returns=back("gtm.clear_field", "company", "source", "field"),
    ),
    act(
        "clear_field",
        "Drop a value set by hand and use the researched one.",
        "Use the researched {field} of {company}",
        "Use it",
        _field(lambda _action: None, "{field} of {company} comes from research again."),
        _COMPANY,
        _FIELD,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Set the value by hand again",
        example="Use the researched employees of Acme",
        covers=(f"DELETE {_ONE}/fields/{{field}}",),
    ),
    act(
        "keep_field",
        "Use a value set by hand again after research replaced it.",
        "Use the {field} of {company} set by hand",
        "Use it",
        _field(lambda _action: {"revert": True}, "{field} of {company} is the one set by hand."),
        _COMPANY,
        _FIELD,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Use the researched value",
        example="Use my value for the employees of Acme again",
        covers=(f"POST {_ONE}/fields/{{field}}/revert",),
        returns=back("gtm.clear_field", "company", "source", "field"),
    ),
    act(
        "stop_research",
        "Stop the research of a catalog.",
        "Stop the research of {source}",
        "Stop it",
        _stop,
        _CATALOG,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Read the catalog again; what was found is kept",
        example="Stop the GTM research",
        covers=("POST /gtm/catalogs/{source_name}/stop", "stop_gtm_catalog_research"),
        returns=back("gtm.read_catalog", "source"),
    ),
    act(
        "read_catalog",
        "Read a company catalog again and research what is due.",
        "Read {source} again",
        "Read it",
        _sync,
        _CATALOG,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Stop the research",
        example="Read the company catalog again",
        covers=("POST /gtm/collections/{source_name}/sync", "sync_gtm_collection"),
        cost=COST,
        warn=PAID,
        returns=back("gtm.stop_research", "source"),
    ),
    act(
        "start_run",
        "Research one company without adding it to a catalog.",
        "Research a company once",
        "Research it",
        _start,
        text("company", "its name", needed=False),
        text("website", "its website", needed=False),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Pause the run",
        example="Run research on Acme without adding it",
        covers=("POST /gtm/runs", "start_gtm_run"),
        follow=follow,
        cost=COST,
        warn=PAID,
    ),
    act(
        "step_run",
        "Take a research run one step on.",
        "Take run {run} one step on",
        "Take the step",
        _step,
        _RUN,
        area=AREA,
        level=3,
        right=SOURCES,
        undo="No undo: what it read is kept",
        example="Take that research run one step on",
        covers=("POST /gtm/runs/{run_id}/step", "step_gtm_run"),
        cost="One step of research",
    ),
    act(
        "pause_run",
        "Pause a research run, or let it go on.",
        "Pause or go on with run {run}",
        "Do it",
        _control,
        _RUN,
        Take("paused", "whether it is paused", YES, label="Paused"),
        area=AREA,
        level=3,
        right=SOURCES,
        undo="Set it back",
        example="Pause that research run",
        covers=("POST /gtm/runs/{run_id}/control", "control_gtm_run"),
        returns=lambda c, kb, a: back("gtm.pause_run", "run", paused=not a["paused"])(c, kb, a),
    ),
    act(
        "review_run",
        "Keep what a review of a research run found.",
        "Keep a review of run {run}",
        "Keep it",
        _review,
        _RUN,
        Take("observations", "what the review found, as observations", MAPPING),
        area=AREA,
        level=4,
        right=SOURCES,
        undo="Keep another review",
        example="Keep this review of that run",
        covers=("POST /gtm/runs/{run_id}/review",),
        schedulable=False,
    ),
)
