from __future__ import annotations

import logging
from typing import Any

from pheasant.assistant import claim_check
from pheasant.drafts import document as doc
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

KEPT_CHECKS = 1200


def writer_model(context: ServiceContext, credential: Any = None) -> Any:
    from pheasant.assistant.answering import resolve_llm
    from pheasant.services import models, region_controls
    from pheasant.services.errors import SpendLimitRefused

    try:
        region_controls.require_budget()
    except SpendLimitRefused:
        return None
    settings = getattr(context.config, "assistant", None)
    if settings is not None and not getattr(settings, "enabled", True):
        return None
    return resolve_llm(models.effective(context).config, credential)


def passages_for(document: dict[str, Any], unit: dict[str, Any]) -> list[dict[str, Any]]:
    by_index = doc.source_by_index(document)
    return [
        by_index[n]
        for n in unit["citations"]
        if n in by_index and by_index[n].get("status") != "gone"
    ]


def checkable(document: dict[str, Any], only: set[str] | None = None) -> list[dict[str, Any]]:
    return [
        unit
        for _section, unit in doc.sentences(document)
        if unit["citations"] and unit["origin"] != "added" and (only is None or unit["id"] in only)
    ]


def judge(
    document: dict[str, Any], llm: Any, *, only: set[str] | None = None, force: bool = False
) -> dict[str, dict[str, Any]]:
    kept = document.get("checks") or {}
    model = claim_check.model_name(llm)
    found: dict[str, dict[str, Any]] = {}
    waiting: list[dict[str, Any]] = []
    for unit in checkable(document, only):
        passages = passages_for(document, unit)
        key = claim_check.cache_key(unit["text"], [p["text"] for p in passages], model)
        if not passages:
            found[unit["id"]] = {
                "state": "not_backed",
                "claims": [],
                "note": "The cited document is no longer in the knowledge base.",
                "key": key,
                "by": "words",
            }
        elif key in kept and not force:
            found[unit["id"]] = {**kept[key], "key": key}
        else:
            waiting.append(
                {"id": unit["id"], "text": unit["text"], "passages": passages, "key": key}
            )
    judged = claim_check.check(waiting, llm)
    for item in waiting:
        found[item["id"]] = {**judged[item["id"]], "key": item["key"]}
    return found


def record(document: dict[str, Any], found: dict[str, dict[str, Any]], seen: dict[str, str]) -> int:
    kept = document.setdefault("checks", {})
    changed = 0
    for _section, unit in doc.sentences(document):
        verdict = found.get(unit["id"])
        if verdict is None or seen.get(unit["id"]) != fingerprint(unit):
            continue
        before = unit.get("state")
        unit["check"] = {key: value for key, value in verdict.items() if key != "key"}
        kept[verdict["key"]] = unit["check"]
        if unit.get("stale") and verdict["state"] == "backed":
            unit.pop("stale")
        changed += before != doc.state_of(unit)
    while len(kept) > KEPT_CHECKS:
        kept.pop(next(iter(kept)))
    return changed


def fingerprint(unit: dict[str, Any]) -> str:
    return f"{unit['text']}\x1f{unit['citations']}"


def fingerprints(document: dict[str, Any]) -> dict[str, str]:
    return {unit["id"]: fingerprint(unit) for _section, unit in doc.sentences(document)}


def oppositions(document: dict[str, Any], llm: Any) -> dict[str, str]:
    from pheasant.drafts.words import content_words

    added = [
        unit
        for _section, unit in doc.sentences(document)
        if unit["origin"] == "added" and not unit.get("uncontested")
    ]
    if not added:
        return {}
    sources = [s for s in document.get("sources") or [] if s.get("status") != "gone"]
    wanted = set().union(*(content_words(unit["text"]) for unit in added))
    ranked = sorted(sources, key=lambda s: -len(wanted & content_words(str(s.get("text") or ""))))
    items = [{"id": unit["id"], "text": unit["text"]} for unit in added]
    return claim_check.contradictions(items, ranked[:16], llm)


def conflicts_between(
    context: ServiceContext, document: dict[str, Any], llm: Any
) -> list[dict[str, Any]]:
    from pheasant.assistant import conflicts
    from pheasant.services import conflicts as conflict_service

    if llm is None or not conflict_service.enabled(context.config, None):
        return []
    cited = {n for _section, unit in doc.sentences(document) for n in unit["citations"]}
    payload = {
        "question": document.get("request") or document["title"],
        "citations": [
            {
                "index": source["index"],
                "chunk_id": source.get("chunk_id"),
                "source_id": source["source"],
                "relative_path": source["path"],
                "used": True,
            }
            for source in document.get("sources") or []
            if source["index"] in cited and source.get("chunk_id")
        ],
    }
    if len(payload["citations"]) < 2:
        return []
    try:
        block = conflicts.check(
            payload,
            state=context.state,
            kb_id=context.knowledge_base(),
            settings=context.config.assistant.conflicts,
            llm=llm,
        )
    except Exception:
        logger.warning("could not compare the sources of a draft", exc_info=True)
        return []
    return [
        {
            "between": [pair["a"].get("index"), pair["b"].get("index")],
            "kind": pair.get("label") or pair.get("stance"),
            "text": pair.get("claim"),
        }
        for pair in block["pairs"]
    ]


def compact(document: dict[str, Any]) -> dict[str, Any]:
    weak = []
    for section, unit in doc.sentences(document):
        if unit["state"] in doc.ATTENTION or unit.get("stale"):
            check = unit.get("check") or {}
            weak.append(
                {
                    "sentence": unit["id"],
                    "section": section["title"],
                    "text": unit["text"],
                    "state": unit["state"],
                    "why": unit.get("stale_note") if unit.get("stale") else check.get("note"),
                    "citations": unit["citations"],
                }
            )
    return {
        "draft_id": document["id"],
        "revision": document["revision"],
        "support": document.get("support"),
        "needs_work": weak,
        "ready": document.get("ready") or [],
        "sections_missing_rules": sorted(
            {str(rule["section"]) for rule in document.get("ready") or [] if not rule["met"]}
            - {"None"}
        ),
        "gaps": [
            {"section": s["title"], "text": s["gap"]} for s in document["sections"] if s.get("gap")
        ],
        "conflicts": document.get("conflicts") or [],
        "follow_ups": doc.follow_ups(document),
        "checked_by": document.get("checked_by"),
        "sentences": [
            {
                "id": unit["id"],
                "state": unit["state"],
                "claims": (unit.get("check") or {}).get("claims") or [],
            }
            for _section, unit in doc.sentences(document)
        ],
    }
