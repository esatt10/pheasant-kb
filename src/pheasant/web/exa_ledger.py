from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import cache_key, exa_calls
from pheasant.telemetry import usage as metering
from pheasant.telemetry.metrics import REGISTRY
from pheasant.web.exa import ExaCall

logger = logging.getLogger(__name__)

PRUNE_SECONDS = 3600.0
_PRUNED: dict[Any, float] = {}
_PRUNE_LOCK = threading.Lock()


def _identity() -> tuple[str, str]:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    if identity is None:
        return "", ""
    tenant = (identity.tenant_id if identity.is_person else "") or ""
    return (identity.principal or ""), tenant


def _prune(state: Any, log_days: int) -> None:
    now = time.monotonic()
    with _PRUNE_LOCK:
        last = _PRUNED.get(cache_key.of(state))
        if last is not None and now - last < PRUNE_SECONDS:
            return
        _PRUNED[cache_key.of(state)] = now
    before = (datetime.now(UTC).date() - timedelta(days=max(1, int(log_days)))).isoformat()
    exa_calls.prune(state, before)


def recorder(
    state: Any,
    *,
    workspace: str,
    kb_id: str,
    feature: str,
    connection: str,
    caller: str = "",
    redacted: bool = False,
    key_owner: str = "workspace",
    log_days: int = 180,
) -> Callable[[ExaCall], None]:
    def record(call: ExaCall) -> None:
        principal, tenant = _identity()
        try:
            exa_calls.record(
                state,
                {
                    "workspace_id": workspace,
                    "kb_id": kb_id,
                    "principal": principal,
                    "tenant_id": tenant,
                    "caller": caller or metering.current_channel(),
                    "feature": feature,
                    "endpoint": call.endpoint,
                    "search_type": call.search_type,
                    "resolved_type": call.resolved_type,
                    "category": call.category,
                    "subject": "" if redacted else call.subject,
                    "redacted": 1 if redacted else 0,
                    "requested": call.requested,
                    "results": call.results,
                    "cost_micros": call.cost_micros,
                    "cost_source": call.cost_source,
                    "latency_ms": call.latency_ms,
                    "outcome": call.outcome,
                    "error": call.error,
                    "request_id": call.request_id,
                    "connection": connection,
                    "key_owner": key_owner,
                },
            )
        except Exception:  # noqa: BLE001 - a lost log row never fails the search
            logger.warning("could not record an Exa call", exc_info=True)
        try:
            metering.METER.priced_call(
                metering.WEB_SEARCH,
                f"exa:{call.search_type or call.endpoint}",
                call.cost_micros,
                call.latency_ms / 1000,
                ok=call.outcome == "ok",
                workspace=workspace,
            )
            REGISTRY.inc("pheasant_exa_calls_total", feature=feature, outcome=call.outcome)
            if call.cost_micros:
                REGISTRY.inc(
                    "pheasant_exa_cost_micros_total", value=float(call.cost_micros), feature=feature
                )
        except Exception:  # noqa: BLE001 - metering never fails the search
            logger.warning("could not meter an Exa call", exc_info=True)
        try:
            _prune(state, log_days)
        except Exception:  # noqa: BLE001 - the next hour prunes again
            logger.warning("could not prune the Exa call log", exc_info=True)

    return record


def client(
    state: Any,
    key: str,
    settings: Any,
    *,
    workspace: str,
    kb_id: str,
    feature: str,
    connection: str,
    caller: str = "",
    redacted: bool = False,
) -> Any:
    import hashlib

    from pheasant.web.exa import ExaClient

    return ExaClient(
        key,
        endpoint=settings.exa_endpoint,
        websets_path=settings.exa_websets_path,
        timeout=settings.exa_timeout_seconds,
        recorder=recorder(
            state,
            workspace=metering.workspace_token(workspace),
            kb_id=kb_id,
            feature=feature,
            connection=connection,
            caller=caller,
            redacted=redacted,
            log_days=settings.exa_log_days,
        ),
        user_identifier=hashlib.sha256(f"pheasant:{workspace}".encode()).hexdigest()[:32],
    )
