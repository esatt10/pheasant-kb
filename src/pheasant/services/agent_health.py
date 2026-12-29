from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.services.agent_act import (
    ADMIN,
    EVALUATION,
    JOBS,
    LIST,
    NUMBER,
    SETTINGS,
    TUNING,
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
    text,
)
from pheasant.services.errors import InvalidRequest

HEALTH, QUALITY, ACTIVITY = "Health", "Search quality", "Activity"


def _job(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    rows = [
        {**one, "name": str(one.get("title") or one.get("label") or one.get("kind") or one["id"])}
        for one in desk(context).jobs.list(active_only=False, limit=200)
    ]
    held = pick(rows, value, "job", "name", "id")
    return {"_settled": {"job": held["name"], "id": held["id"]}}


def _feed(context: Any, kb_id: str, _action: Values) -> str:
    from pheasant.services import activity

    activity.clear_extension_activity(context, kb_id)
    return "The finished work of the apps is cleared from the list."


def _held_item(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import upkeep

    rows = upkeep.describe(context)["held"]
    held = pick(rows, value, "held item", "label", "id")
    return {"_settled": {"item": held["label"], "id": held["id"]}}


def _held(restore: bool) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import upkeep

        (upkeep.restore if restore else upkeep.remove)(context, action["id"])
        return f"{action['item']} is {'back' if restore else 'gone for good'}."

    return run


def _upkeep(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import upkeep

    told = upkeep.run(context, apply=bool(action.get("apply")))
    count = len(told.get("items") or told.get("found") or [])
    return f"{count} things are {'put on hold' if action.get('apply') else 'ready to tidy'}."


def _repair(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import upkeep

    upkeep.decide(context, list(action["repairs"]), action["decision"])
    return "It is being repaired." if action["decision"] == "again" else "It is left as it is."


def _capacity(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import fleet

    fleet.request_capacity(
        context,
        quantity=int(action.get("quantity") or 1),
        reason=action["reason"],
        kind=action.get("what") or "slots",
    )
    return "The operator is asked."


def _peer(context: Any, _kb: str, action: Values) -> str:
    from pheasant.federation import regions

    peer = {"region_id": action["name"], "endpoint": action["address"]}
    try:
        regions.register_peer(context.state, {**peer, "enabled": bool(action.get("enabled", True))})
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    return f"{action['name']} is a known region."


def _telemetry(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import telemetry_status

    told = telemetry_status.test(context, action["destination"])
    return f"{action['destination']}: {told.get('detail') or told.get('status') or 'sent'}."


def _baseline(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import retrieval_configurations

    retrieval_configurations.save_base(context, action["name"])
    return f"Today's search settings are kept as {action['name']}."


def _seal(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import snapshots

    snapshots.seal(context, snapshots.SealRequest(knowledge_base=kb_id, label=action.get("label")))
    return "This state is kept as a reference."


def _drop_run(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import job_history

    job_history.delete_evaluation(context, action["run"])
    return "The measurement is deleted."


ACTIONS = (
    act(
        "jobs.clear",
        "Take a finished job out of the list.",
        "Clear {job}",
        "Clear it",
        on_desk("clear_job", "{job} is cleared.", "id"),
        text("job", "the job", find=_job, holds=("id",)),
        area=ACTIVITY,
        level=3,
        right=JOBS,
        undo="No undo: its result can still be read by its id",
        example="Clear the export job",
        covers=("DELETE /jobs/{job_id}",),
        whole=True,
    ),
    act(
        "jobs.clear_finished",
        "Take every finished job out of the list.",
        "Clear every finished job",
        "Clear them",
        on_desk("clear_jobs", "The finished jobs are cleared."),
        area=ACTIVITY,
        level=3,
        right=JOBS,
        undo="No undo: their results can still be read by their ids",
        example="Clear the finished jobs",
        covers=("DELETE /jobs", "DELETE /jobs/history"),
        whole=True,
    ),
    act(
        "activity.clear_apps",
        "Take finished work of apps, such as research runs, out of the activity list.",
        "Clear the finished work of apps",
        "Clear it",
        _feed,
        area=ACTIVITY,
        level=3,
        right=USE,
        undo="No undo: the work itself stays",
        example="Clear the finished app activity",
        covers=("DELETE /activity/extensions",),
    ),
    act(
        "health.bring_back",
        "Bring back a file that upkeep put on hold.",
        "Bring back {item}",
        "Bring back",
        _held(True),
        text("item", "the held item", find=_held_item, holds=("id",)),
        area=HEALTH,
        level=3,
        right="sources.manage",
        undo="No undo: upkeep holds it again if it stays unused",
        example="Bring back the held upload",
        covers=("POST /region/upkeep/holds/{item_id}/restore",),
        whole=True,
    ),
    act(
        "health.remove_held",
        "Remove a held file for good.",
        "Remove {item} for good",
        "Remove it",
        _held(False),
        text("item", "the held item", find=_held_item, holds=("id",)),
        area=HEALTH,
        level=5,
        right=ADMIN,
        undo="No undo: it is gone for good",
        example="Remove the held upload for good",
        covers=("DELETE /region/upkeep/holds/{item_id}",),
        warn="It cannot be brought back.",
        whole=True,
        schedulable=False,
    ),
    act(
        "health.tidy",
        "Look for files nothing uses, and put them on hold when asked.",
        "Look for files nothing uses",
        "Do it",
        _upkeep,
        Take("apply", "whether to put them on hold now", YES, needed=False, label="Hold them"),
        area=HEALTH,
        level=4,
        right=ADMIN,
        undo="Bring them back within 14 days",
        example="Look for files nothing uses",
        covers=("POST /region/upkeep/run", "region_upkeep"),
        whole=True,
    ),
    act(
        "health.repair",
        "Repair something Health found, or leave it.",
        "Decide on a repair",
        "Do it",
        _repair,
        Take("repairs", "the repairs", LIST, label="Repairs"),
        choice("decision", "again to repair it, or drop to leave it", "again", "drop"),
        area=HEALTH,
        level=4,
        right=ADMIN,
        undo="No undo: a repair rebuilds what was broken",
        example="Repair what Health found",
        covers=("POST /region/upkeep/repairs",),
        whole=True,
        schedulable=False,
    ),
    act(
        "health.ask_for_room",
        "Ask the operator for more room or more knowledge bases.",
        "Ask the operator for more",
        "Ask",
        _capacity,
        text("reason", "why"),
        choice("what", "slots or storage", "slots", "storage", needed=False),
        Take("quantity", "how many", NUMBER, needed=False),
        area=HEALTH,
        level=4,
        right=ADMIN,
        undo="No undo: the operator has been asked",
        example="Ask for more storage",
        covers=("POST /fleet/requests", "request_capacity"),
        whole=True,
    ),
    act(
        "health.add_region",
        "Add another region this one knows.",
        "Add the region {name}",
        "Add it",
        _peer,
        text("name", "its name"),
        text("address", "its address"),
        Take("enabled", "whether it counts", YES, needed=False),
        area=HEALTH,
        level=4,
        right=SETTINGS,
        undo="Add it again turned off",
        example="Add the region west at https://west.example.com",
        covers=("POST /federation/regions",),
        whole=True,
        schedulable=False,
    ),
    act(
        "health.test_telemetry",
        "Send a test to where telemetry goes.",
        "Test {destination}",
        "Test it",
        _telemetry,
        text("destination", "which destination"),
        area=HEALTH,
        level=3,
        right=ADMIN,
        undo="Nothing to undo",
        example="Test the OTLP destination",
        covers=("POST /telemetry/test", "test_telemetry_destination"),
        whole=True,
    ),
    act(
        "quality.measure",
        "Measure how well search finds what people needed.",
        "Measure search",
        "Measure it",
        on_desk("evaluate", "Search is being measured. The result is on the Quality page."),
        area=QUALITY,
        level=3,
        right=EVALUATION,
        undo="Nothing to undo: it only reads",
        example="Measure search quality",
        covers=("POST /evaluation/run", "start_evaluation"),
        whole=True,
    ),
    act(
        "quality.delete_measurement",
        "Delete a finished measurement.",
        "Delete the measurement {run}",
        "Delete it",
        _drop_run,
        text("run", "its id"),
        area=QUALITY,
        level=5,
        right=EVALUATION,
        undo="No undo: measure again",
        example="Delete the measurement run_123",
        covers=("DELETE /evaluation/runs/{run_id}", "delete_evaluation_run"),
        whole=True,
    ),
    act(
        "quality.tune",
        "Look for better search settings. Nothing changes until they are put to use.",
        "Look for better search settings",
        "Look",
        on_desk("tune", "Better search settings are being looked for."),
        area=QUALITY,
        level=3,
        right=TUNING,
        undo="Stop it",
        example="Tune search",
        covers=("POST /tuning/run", "start_retrieval_tuning"),
        whole=True,
    ),
    act(
        "quality.stop_tuning",
        "Stop looking for better search settings.",
        "Stop looking for better search settings",
        "Stop",
        on_desk("stop_tuning", "It stops at the next step."),
        area=QUALITY,
        level=3,
        right=TUNING,
        undo="Start it again",
        example="Stop tuning search",
        covers=("POST /tuning/cancel", "cancel_retrieval_tuning"),
        whole=True,
    ),
    act(
        "quality.use_settings",
        "Put search settings that were found to use.",
        "Use the search settings {bundle}",
        "Use them",
        on_desk("apply_bundle", "Everyone searches with those settings now.", "bundle"),
        text("bundle", "their id"),
        area=QUALITY,
        level=4,
        right=TUNING,
        undo="Go back to the earlier settings",
        example="Use the search settings bundle_123",
        covers=("POST /tuning/bundles/apply", "apply_tuning_bundle"),
        returns=back("quality.earlier_settings"),
        whole=True,
        schedulable=False,
    ),
    act(
        "quality.earlier_settings",
        "Go back to the search settings before, or to the built-in ones.",
        "Go back to earlier search settings",
        "Go back",
        on_desk("rollback_bundle", "The earlier search settings count again.", "to"),
        text("to", "which ones, or base for the built-in ones", needed=False),
        area=QUALITY,
        level=4,
        right=TUNING,
        undo="Put the later ones to use",
        example="Go back to the built-in search settings",
        covers=("POST /tuning/bundles/rollback", "rollback_tuning_bundle"),
        whole=True,
        schedulable=False,
    ),
    act(
        "quality.pin",
        "Keep some search settings as they are when better ones are looked for.",
        "Keep some search settings fixed",
        "Keep them",
        on_desk("pin", "Those search settings stay as they are.", "names"),
        Take("names", "the settings", LIST),
        area=QUALITY,
        level=3,
        right=TUNING,
        undo="Set another list",
        example="Keep the title weight as it is",
        covers=("PATCH /tuning/pinned", "pin_retrieval_parameters"),
        whole=True,
    ),
    act(
        "quality.keep_settings",
        "Keep today's search settings under a name.",
        "Keep today's search settings as {name}",
        "Keep them",
        _baseline,
        text("name", "a name"),
        area=QUALITY,
        level=3,
        right=TUNING,
        undo="No undo: it only keeps a copy",
        example="Keep the search settings as before-launch",
        covers=("POST /tuning/baselines/{name}", "save_retrieval_baseline"),
        whole=True,
    ),
    act(
        "quality.delete_tuning",
        "Delete a finished search for better settings.",
        "Delete {experiment}",
        "Delete it",
        on_desk("delete_experiment", "It is deleted. Settings in use stay.", "experiment"),
        text("experiment", "its id"),
        area=QUALITY,
        level=5,
        right=TUNING,
        undo="No undo: look again",
        example="Delete the tuning run exp_123",
        covers=("DELETE /tuning/experiments/{experiment_id}", "delete_tuning_experiment"),
        whole=True,
    ),
    act(
        "quality.seal",
        "Keep the state of a knowledge base as a reference for measurements.",
        "Keep this state as a reference",
        "Keep it",
        _seal,
        text("label", "a name", needed=False),
        area=QUALITY,
        level=3,
        right="sources.manage",
        undo="No undo: it only keeps a reference",
        example="Seal a snapshot called before-launch",
        covers=("POST /snapshots/seal", "seal_snapshot"),
    ),
)
