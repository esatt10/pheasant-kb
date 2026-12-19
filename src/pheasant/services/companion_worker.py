"""Background service coordinating enrichment with committed document storage."""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from pheasant.persistence.question_companions import process_job, reconcile

logger = logging.getLogger(__name__)


def content_policy(state, config, kb):
    """Read and validate the effective guard policy without defaulting on errors."""
    from pheasant.security import content_guard as guard

    configured = getattr(config, "knowledge_base_id", None)
    if not configured or not kb:
        raise ValueError("content policy unavailable")
    policy = guard.config_policy(config)
    for origin in dict.fromkeys((configured, kb)):
        rows = state.rows(
            "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?",
            (origin, guard.SECTION),
        )
        if len(rows) > 1:
            raise ValueError("content policy unavailable")
        data = json.loads(rows[0]["data_json"]) if rows else {}
        if not isinstance(data, dict):
            raise ValueError("content policy unavailable")
        if "custom_patterns" in data:
            guard.validate_patterns(data["custom_patterns"])
        if "actions" in data:
            guard.validate_actions(data["actions"])
        if "enabled" in data and type(data["enabled"]) is not bool:
            raise ValueError("content policy unavailable")
        if "disabled" in data and (
            not isinstance(data["disabled"], list)
            or any(not isinstance(value, str) for value in data["disabled"])
        ):
            raise ValueError("content policy unavailable")
        if origin != configured:
            data = {key: value for key, value in data.items() if key in guard.PER_KB}
            if "actions" in data:
                data["actions"] = {**policy.actions, **data["actions"]}
        policy = guard.policy_from(data, policy)
    return policy


class CompanionService:
    def __init__(self, state: Any, config: Any = None):
        self.state = state
        self.config = config
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="question-companions", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                from pheasant.services.companion_enrichment import configured_enrich

                def enrich(state, kb, source, units, lineage_id, revision, *, path):
                    policy = content_policy(state, self.config, kb)
                    result = configured_enrich(
                        state,
                        kb,
                        source,
                        units,
                        lineage_id,
                        revision,
                        path=path,
                        guard_policy=policy,
                    )
                    if content_policy(state, self.config, kb) != policy:
                        return {"status": "policy_changed", "questions": []}
                    return result

                job = process_job(self.state, enrich=enrich)
                count = reconcile(self.state, enrich=enrich)
                count += int(job)
            except Exception:  # noqa: BLE001 - retry after transient database failure
                logger.warning("Question companion reconciliation failed", exc_info=True)
                count = 0
            self._stop.wait(2 if count else 10)
