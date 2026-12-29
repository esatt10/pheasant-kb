from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import FastAPI
from pydantic import ValidationError

from pheasant.services.desk import Desk
from pheasant.services.errors import InvalidRequest


def _endpoints(app: FastAPI) -> dict[tuple[str, str], Callable[..., Any]]:
    return {
        (method, route.path): route.endpoint
        for route in app.routes
        for method in getattr(route, "methods", None) or ()
        if hasattr(route, "endpoint")
    }


def _body(model: Any, values: Mapping[str, Any]) -> Any:
    stray = sorted(set(values) - set(model.model_fields))
    if stray:
        known = ", ".join(sorted(model.model_fields))
        raise InvalidRequest(f"There is no {', '.join(stray)} here. Say one of {known}.")
    try:
        return model(**values)
    except ValidationError as exc:
        wrong = "; ".join(f"{one['loc'][-1]}: {one['msg']}" for one in exc.errors()[:3])
        raise InvalidRequest(wrong) from exc


def fill_desk(desk: Desk, app: FastAPI) -> None:
    bodies = sys.modules["pheasant.api.app"]

    held = _endpoints(app)
    desk.jobs = app.state.jobs

    def call(method: str, path: str) -> Callable[..., Any]:
        return held[(method, path)]

    desk.calls.update(
        {
            "update_source": lambda name, changes: call("PUT", "/sources/{source_id}")(
                name, _body(bodies.UpdateSourceRequest, changes)
            ),
            "disable_source": call("POST", "/sources/{source_id}/disable"),
            "promote_source": lambda name, write=False: call(
                "POST", "/sources/{source_id}/promote"
            )(name, bodies.PromoteSourceRequest(write=write)),
            "patch_section": lambda section, values: call("PATCH", "/config/section/{section}")(
                section, bodies.ConfigSectionRequest(values=dict(values), persist=True)
            ),
            "update_identity": lambda **given: call("PUT", "/knowledge-base")(
                _body(bodies.KnowledgeBaseRequest, given)
            ),
            "answering": lambda values: call("PUT", "/assistant/retrieval")(
                _body(bodies.RetrievalRequest, values)
            ),
            "embeddings": lambda values: call("PUT", "/search/embeddings")(
                _body(bodies.EmbeddingsRequest, values)
            ),
            "rebuild_vectors": call("POST", "/search/embeddings/reindex"),
            "clear_job": lambda id: call("DELETE", "/jobs/{job_id}")(id),
            "clear_jobs": call("DELETE", "/jobs"),
            "evaluate": lambda: call("POST", "/evaluation/run")(
                bodies.EvaluationRunRequest(force=True)
            ),
            "tune": lambda: call("POST", "/tuning/run")(bodies.TuningRunRequest(force=True)),
            "stop_tuning": lambda: call("POST", "/tuning/cancel")(bodies.TuningCancelRequest()),
            "apply_bundle": lambda bundle: call("POST", "/tuning/bundles/apply")(
                bodies.TuningApplyRequest(bundle_id=bundle, applied_by="agent")
            ),
            "rollback_bundle": lambda to="base": call("POST", "/tuning/bundles/rollback")(
                bodies.TuningRollbackRequest(to=to)
            ),
            "pin": lambda names: call("PATCH", "/tuning/pinned")(
                bodies.TuningPinRequest(pinned=list(names))
            ),
            "delete_experiment": lambda experiment: call(
                "DELETE", "/tuning/experiments/{experiment_id}"
            )(experiment),
            "consolidate": call("POST", "/artifacts/consolidate"),
            "synthesize": call("POST", "/artifacts/synthesize"),
        }
    )
