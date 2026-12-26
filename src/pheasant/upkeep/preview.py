from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from pheasant.upkeep import registry, rules


class UnknownPreviewError(ValueError):
    pass


def extension_rules(problems: list[dict[str, str]] | None = None) -> list[rules.Tidy]:
    found: list[rules.Tidy] = []
    for name, declared in registry.extension_upkeep().items():
        try:
            found += [rules.aged(rule) for rule in declared.aged]
            found += list(declared.rules()) if declared.rules is not None else []
        except Exception as exc:  # noqa: BLE001 - reported, and the others still run
            if problems is not None:
                problems.append({"id": name, "label": name, "error": str(exc)[:300]})
    return found


def moment_of(preview_id: str) -> datetime:
    moment, _, digest = str(preview_id or "").rpartition("~")
    try:
        found = datetime.fromisoformat(moment)
    except ValueError as exc:
        raise UnknownPreviewError("this is not the id of a preview") from exc
    if found.tzinfo is None or not digest:
        raise UnknownPreviewError("this is not the id of a preview")
    return found


def build(env: rules.Env) -> dict[str, Any]:
    now: list[dict[str, Any]] = []
    parts: list[str] = []
    problems: list[dict[str, str]] = []
    for tidy in rules.tidies(extension_rules(problems)):
        try:
            count, size = tidy.count(env)
        except Exception as exc:  # noqa: BLE001 - one rule never hides the others
            problems.append({"id": tidy.id, "label": tidy.label, "error": str(exc)[:300]})
            continue
        if count:
            now.append(
                {
                    "id": tidy.id,
                    "label": tidy.label,
                    "reason": tidy.reason,
                    "count": count,
                    "bytes": size,
                }
            )
            names = tidy.names(env) if tidy.names is not None else []
            parts.append(f"{tidy.id}:{count}:{','.join(sorted(names))}")
    held: list[dict[str, Any]] = []
    for rule in rules.HOLDS:
        try:
            for item in rules.ripe(env, rule):
                if rules.still_unused(env, rule, item):
                    held.append({"rule_label": rule.label, **shown(item)})
                    parts.append(f"hold:{item['id']}")
        except Exception as exc:  # noqa: BLE001 - one rule never hides the others
            problems.append({"id": rule.id, "label": rule.label, "error": str(exc)[:300]})
    digest = hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()[:16]
    return {
        "id": f"{env.now.isoformat(timespec='seconds')}~{digest}",
        "goes_now": now,
        "to_hold": held,
        "frees_now_bytes": sum(entry["bytes"] for entry in now),
        "holds_bytes": sum(entry["bytes"] for entry in held),
        "hold_days": int(env.settings.hold_days),
        "problems": problems,
    }


def shown(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["id"],
        "rule": item["rule"],
        "label": item["label"],
        "reason": item["reason"],
        "bytes": int(item["bytes"]),
        "knowledge_base": item["kb_id"],
        "state": item["state"],
        "first_seen_at": item["first_seen_at"],
        "held_at": item["held_at"],
        "remove_after": item["remove_after"],
        "finished_at": item["finished_at"],
    }
