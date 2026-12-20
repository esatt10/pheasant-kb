"""Cross-region Pheasant federation adapter with cycle detection and deadline propagation."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from pheasant.request_budget import remaining_seconds

CAPABILITY = "composition_v1"
VISITED_HEADER = "X-Pheasant-Visited-Regions"
DEADLINE_HEADER = "X-Pheasant-Deadline-Ms"


def local_region_id() -> str:
    return os.environ.get("PHEASANT_REGION_ID", "local").strip() or "local"


def search_peer(
    endpoint: str,
    query: str,
    *,
    token: str = "",
    region_id: str = "",
    visited: tuple[str, ...] = (),
    max_results: int = 8,
    timeout_seconds: float = 2.5,
) -> dict[str, Any]:
    """Query a peer Pheasant region over HTTP while preventing cyclic federation."""
    me = local_region_id()
    seen = {v.strip() for v in visited if v.strip()}
    if me in seen or (region_id and region_id in seen):
        return {"skipped": "cycle_detected", "region_id": region_id, "results": []}

    rem = remaining_seconds()
    effective_timeout = (
        min(float(timeout_seconds), max(0.05, rem)) if rem is not None else float(timeout_seconds)
    )
    headers = {
        "Content-Type": "application/json",
        "X-Pheasant-Capabilities": CAPABILITY,
        VISITED_HEADER: ",".join(sorted(seen | {me})),
        DEADLINE_HEADER: str(int(effective_timeout * 1000)),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = urljoin(endpoint.rstrip("/") + "/", "search")
    body = json.dumps({"query": query, "max_results": max(1, int(max_results))}).encode("utf-8")
    req = Request(url, data=body, headers=headers, method="POST")
    with urlopen(req, timeout=max(0.05, effective_timeout)) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    remote_run = (payload.get("receipt") or {}).get("run_id")
    hits = []
    for item in payload.get("results") or []:
        hits.append(
            {
                **item,
                "origin": "federated_region",
                "region_id": region_id or endpoint,
                "remote_run_id": remote_run,
            }
        )
    return {
        "region_id": region_id or endpoint,
        "remote_run_id": remote_run,
        "results": hits,
    }


def list_peers(state: Any) -> list[dict[str, Any]]:
    try:
        raw = state.get_fingerprint("federation:regions")
        return list(json.loads(raw)) if raw else []
    except Exception:  # noqa: BLE001 - empty peer list
        return []


def register_peer(state: Any, peer: dict[str, Any]) -> list[dict[str, Any]]:
    region_id = str(peer.get("region_id") or "").strip()
    endpoint = str(peer.get("endpoint") or "").strip()
    if not region_id or not endpoint.startswith(("http://", "https://")):
        raise ValueError("region_id and http(s) endpoint required")
    peers = [p for p in list_peers(state) if p.get("region_id") != region_id]
    peers.append(
        {
            "region_id": region_id,
            "endpoint": endpoint,
            "enabled": bool(peer.get("enabled", True)),
        }
    )
    state.set_fingerprint("federation:regions", "peers-v1", json.dumps(peers, sort_keys=True))
    return peers
