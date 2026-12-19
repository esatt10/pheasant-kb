"""Routes for evaluated retrieval routing policies and cross-region federation."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from pheasant.federation import regions
from pheasant.tuning import routing_policy


class PolicyEvalBody(BaseModel):
    policy_id: str
    mrr: float
    baseline_mrr: float
    p95_ms: float
    max_p95_ms: float = 2000.0
    samples: int = 0
    weights: dict[str, dict[str, Any]] | None = None


class RegionPeerBody(BaseModel):
    region_id: str
    endpoint: str
    enabled: bool = True


def register_scale_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/tuning/routing-policy")
    def get_routing_policy() -> dict[str, Any]:
        return routing_policy.active_policy(services.state)

    @app.post("/tuning/routing-policy/evaluate")
    def evaluate_routing_policy(body: PolicyEvalBody) -> dict[str, Any]:
        candidate = routing_policy.RoutingCandidate(
            policy_id=body.policy_id,
            weights=body.weights or dict(routing_policy.DEFAULT_POLICY),
            mrr=body.mrr,
            baseline_mrr=body.baseline_mrr,
            p95_ms=body.p95_ms,
            max_p95_ms=body.max_p95_ms,
            samples=body.samples,
        )
        result = routing_policy.evaluate_candidate(candidate)
        if result["promoted"]:
            routing_policy.save_policy(services.state, result)
        return result

    @app.get("/federation/regions")
    def list_regions() -> dict[str, Any]:
        return {
            "local_region_id": regions.local_region_id(),
            "peers": regions.list_peers(services.state),
        }

    @app.post("/federation/regions")
    def add_region(body: RegionPeerBody) -> dict[str, Any]:
        try:
            peers = regions.register_peer(services.state, body.model_dump())
            return {"local_region_id": regions.local_region_id(), "peers": peers}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
