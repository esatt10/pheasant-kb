from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import approvals as store
from pheasant.persistence.agent_records import now
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.security import workers
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, acting, agent_settings, kb_scope
from pheasant.services.errors import HoldNotFound, StillLeaving

logger = logging.getLogger(__name__)
DOCUMENT, SOURCE, SAVED, BASE = "document", "source", "saved", "knowledge_base"
LEAVING = "leaving_knowledge_base"
SOON_HOURS = 24.0


def days(context: ServiceContext) -> float:
    return float(agent_settings.rules(context).hold_days)


def keep(
    context: ServiceContext,
    kind: str,
    target: str,
    label: str,
    *,
    kb_id: str | None,
    data: dict[str, Any] | None = None,
    approval: str | None = None,
    who: str | None = None,
) -> str | None:
    from pheasant.services.agent_gate import private_owner

    values = {
        "principal": who or acting.person(None),
        "kb_id": kb_id,
        "private_owner": private_owner(context, kb_id),
        "kind": kind,
        "target": target,
        "label": label,
        "approval_id": approval,
        "data": data,
    }
    return store.hold(context.state, values, days(context))


def _drop_source(context: ServiceContext, source: str) -> Any:
    remove = getattr(context.indexing, "remove_source", None) if context.indexing else None
    return remove(source) if remove is not None else context.engine.remove_source(source)


def remove_base_for_good(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import knowledge_bases

    done = knowledge_bases.remove_now(
        context, kb_id, kb_id, lambda name: _drop_source(context, name), True
    )
    for held in store.holds(context.state, kind=BASE, target=kb_id):
        store.release(context.state, held["id"], store.GONE)
    return done


def remove_source(context: ServiceContext, source: str, approval: str | None = None) -> dict:
    from pheasant.services import audit

    require_permission("sources.manage")
    row = context.state.get_source(source)
    home = owner_of(source, context.config.knowledge_base_id)
    if row is not None and not context.state.source_removed(source):
        config = json.loads(row["config_json"] or "{}")
        keep(
            context,
            SOURCE,
            source,
            local_name(source),
            kb_id=home,
            data={"config": config},
            approval=approval,
        )
    done = _drop_source(context, source)
    audit.record(context.state, "source.removed", "source", source, knowledge_base=home)
    return done if isinstance(done, dict) else {"status": "removed", "source_name": source}


def _source_back(context: ServiceContext, held: dict[str, Any]) -> None:
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.services import archive

    name = held["target"]
    if context.state.get_source(name) is not None:
        raise StillLeaving(held["label"])
    source = PheasantConfig.model_validate({"sources": [held["data"]["config"]]}).sources[0]
    source.enabled = True
    SourceRegistry(context.config, context.state).register_source(source)
    context.config.sources = [one for one in context.config.sources if one.name != name]
    context.config.sources.append(source)
    kb_scope.invalidate()
    archive._indexing(context).start_sync(name)


def _document_back(context: ServiceContext, held: dict[str, Any]) -> None:
    from pheasant.persistence import archive as rows
    from pheasant.services import archive

    source, path = held["data"]["source"], held["data"]["path"]
    if held["data"].get("upload") and not held["file_item"]:
        raise StillLeaving(held["label"])
    if context.state.get_source(source) is None:
        raise HoldNotFound(held["id"])
    rows.remove(context.state, source, [path])
    archive._indexing(context).start_sync(source)


def _saved_back(context: ServiceContext, held: dict[str, Any]) -> None:
    from pheasant.services import artifact_lifecycle

    with kb_scope.bound(held["kb_id"]):
        done = artifact_lifecycle.restore(
            context, artifact_lifecycle.Selection(ids=[held["target"]])
        )
    if done.get("waiting"):
        raise StillLeaving(held["label"])


def _base_back(context: ServiceContext, held: dict[str, Any]) -> None:
    from pheasant.services import knowledge_bases

    knowledge_bases.cancel_purge(context, held["target"])
    knowledge_bases.restore(context, held["target"])


_BACK = {DOCUMENT: _document_back, SOURCE: _source_back, SAVED: _saved_back, BASE: _base_back}


def _files_back(context: ServiceContext, held: dict[str, Any]) -> None:
    from pheasant.services import upkeep
    from pheasant.upkeep import items

    if not held["file_item"]:
        return
    if context.indexing is None or context.indexing.local:
        items.restore(context.state, held["file_item"], held["principal"])
        return
    if upkeep.restore(context, held["file_item"]).get("state") != items.RESTORED:
        raise StillLeaving(held["label"])


def bring_back(context: ServiceContext, hold_id: str) -> dict[str, Any]:
    from pheasant.services import audit

    require_permission("artifacts.manage")
    found = store.holds(context.state, principal=acting.person(None), hold_id=hold_id)
    if not found:
        raise HoldNotFound(hold_id)
    held = found[0]
    if held["kind"] != SAVED:
        require_permission("sources.manage")
    if held["kind"] == SOURCE and context.state.get_source(held["target"]) is not None:
        raise StillLeaving(held["label"])
    if not store.release(context.state, hold_id, store.BACK):
        raise HoldNotFound(hold_id)
    try:
        _files_back(context, held)
        _BACK[held["kind"]](context, held)
    except BaseException:
        store.retake(context.state, hold_id)
        raise
    audit.record(
        context.state,
        "agent.brought_back",
        held["kind"],
        held["target"],
        knowledge_base=held["kb_id"],
    )
    return shown(held) | {"state": store.BACK}


def with_its_file(context: ServiceContext, file_item: str) -> None:
    held = store.of_item(context.state, file_item)
    if held is None or not store.release(context.state, held["id"], store.BACK):
        return
    try:
        _BACK[held["kind"]](context, held)
    except BaseException:
        store.retake(context.state, held["id"])
        raise


def shown(held: dict[str, Any]) -> dict[str, Any]:
    names = ("id", "kind", "label", "kb_id", "held_at", "until", "state", "approval_id")
    return {name: held[name] for name in names}


def listing(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = store.holds(context.state, principal=acting.person(None))
    soon = (datetime.now(UTC) + timedelta(hours=SOON_HOURS)).isoformat()
    return {
        "held": [shown(one) for one in held],
        "days": days(context),
        "leaving_soon": sum(1 for one in held if one["until"] <= soon),
    }


def leaving_soon(context: ServiceContext) -> list[dict[str, Any]]:
    soon = (datetime.now(UTC) + timedelta(hours=SOON_HOURS)).isoformat()
    return store.holds(context.state, principal=acting.person(None), until=soon)


def soon_says(context: ServiceContext, kb_id: str | None) -> str:
    named = [
        str(one["label"]) for one in leaving_soon(context) if kb_id in (None, one.get("kb_id"))
    ]
    if not named:
        return ""
    more = f" and {len(named) - 3} more" if len(named) > 3 else ""
    return f"Within a day this is deleted for good: {', '.join(named[:3])}{more}."


def finish(context: ServiceContext) -> int:
    from pheasant.services import artifacts

    done = 0
    for held in store.holds(context.state, until=now()):
        if held["kind"] == SAVED:
            try:
                with (
                    workers.act_as(workers.UPKEEP),
                    kb_scope.bound_owner(context.state, str(held["kb_id"])),
                ):
                    artifacts._forget(context, held["target"], reason="deleted")
            except Exception:  # noqa: BLE001 - the next round tries again
                logger.warning("a held saved item could not be removed", exc_info=True)
                continue
        done += int(store.release(context.state, held["id"], store.GONE))
    return done
