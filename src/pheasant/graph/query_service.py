from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from contextlib import nullcontext
from functools import wraps
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pheasant.persistence import workspace_scope
from pheasant.security.service_auth import outbound_token
from pheasant.telemetry.interactions import inject_traceparent, note_internal_hop
from pheasant.telemetry.spans import instrument


def _timed_graph_query(fn):
    @wraps(fn)
    def wrapped(self, operation: str, *args, **kwargs):
        started = time.perf_counter()
        try:
            return fn(self, operation, *args, **kwargs)
        finally:
            from pheasant.request_budget import record_active_timing

            record_active_timing(
                "graph_http",
                time.perf_counter() - started,
                operation=operation,
            )

    return wrapped


class GraphQueryError(RuntimeError): ...


def _service_deadline(timeout: float) -> float:
    return max(0.05, timeout - min(0.5, timeout * 0.1))


class GraphQueryClient:
    def __init__(
        self,
        base_url: str,
        token_env: str,
        timeout_seconds: float = 30.0,
        retries: int = 1,
        identity: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_env = token_env
        self.identity = identity
        self.timeout = max(0.1, float(timeout_seconds))
        self.retries = max(0, int(retries))
        self._replica_lock = threading.Lock()
        self._replica_ordinal = 0
        self._replica_addresses: list[str] = []
        self._replica_resolved_at = 0.0
        self._local = threading.local()

    @instrument("http.graph_service", attributes={"server.service": "graph"}, require_parent=True)
    def _post(
        self, target: str, body: bytes, headers: dict[str, str], timeout: float
    ) -> tuple[int, str, bytes]:
        parsed = urlsplit(target)
        key = (parsed.scheme, parsed.hostname, parsed.port)
        connections: dict[tuple[Any, ...], http.client.HTTPConnection]
        connections = self._local.__dict__.setdefault("connections", {})
        secure = parsed.scheme == "https"
        factory = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        path = parsed.path or "/"
        for attempt in range(2):
            connection = connections.get(key)
            reused = connection is not None
            if connection is None:
                connection = factory(parsed.hostname or "", parsed.port, timeout=timeout)
                connections[key] = connection
            connection.timeout = timeout
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
            try:
                connection.request("POST", path, body=body, headers=headers)
                response = connection.getresponse()
                data = response.read()
            except ConnectionError:
                connection.close()
                connections.pop(key, None)
                if reused and attempt == 0:
                    continue
                raise
            except BaseException:
                connection.close()
                connections.pop(key, None)
                raise
            if response.will_close:
                connection.close()
                connections.pop(key, None)
            return response.status, response.reason, data
        raise AssertionError("unreachable")  # pragma: no cover

    def _target(self) -> tuple[str, str | None]:
        parsed = urlsplit(self.base_url)
        host = parsed.hostname
        if parsed.scheme != "http" or not host:
            return f"{self.base_url}/internal/graph/query", None
        try:
            ip_address(host)
            return f"{self.base_url}/internal/graph/query", None
        except ValueError:
            pass
        port = parsed.port or 80
        with self._replica_lock:
            now = time.monotonic()
            if now - self._replica_resolved_at >= 2.0 or not self._replica_addresses:
                try:
                    addresses = []
                    for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
                        address = str(row[4][0])
                        if address not in addresses:
                            addresses.append(address)
                except OSError:
                    addresses = []
                self._replica_addresses = addresses
                self._replica_resolved_at = now
            if not self._replica_addresses:
                return f"{self.base_url}/internal/graph/query", None
            address = self._replica_addresses[self._replica_ordinal % len(self._replica_addresses)]
            self._replica_ordinal += 1
        netloc = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
        path = parsed.path.rstrip("/") + "/internal/graph/query"
        target = urlunsplit((parsed.scheme, netloc, path, "", ""))
        original_host = host if parsed.port is None else f"{host}:{parsed.port}"
        return target, original_host

    @_timed_graph_query
    def query(
        self,
        operation: str,
        *,
        timeout_seconds: float | None = None,
        retries: int | None = None,
        **parameters: Any,
    ) -> Any:
        token = outbound_token(self.token_env, self.identity)
        if not token:
            raise GraphQueryError(
                f"Graph queries require a token in environment variable {self.token_env!r}"
            )
        body = json.dumps(
            {"operation": operation, "parameters": parameters},
            separators=(",", ":"),
        ).encode("utf-8")
        last: Exception | None = None
        timeout = self.timeout if timeout_seconds is None else max(0.1, float(timeout_seconds))
        from pheasant.request_budget import DeadlineExceeded, remaining_seconds

        remaining = remaining_seconds()
        if remaining is not None:
            if remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            timeout = min(timeout, remaining)
        retry_count = self.retries if retries is None else max(0, int(retries))
        for attempt in range(retry_count + 1):
            remaining = remaining_seconds()
            if remaining is not None:
                if remaining <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded")
                timeout = min(timeout, remaining)
            target, host_header = self._target()
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            headers["X-Pheasant-Remaining-Ms"] = str(max(1, int(_service_deadline(timeout) * 1000)))
            if host_header:
                headers["Host"] = host_header
            inject_traceparent(headers)
            headers["X-Pheasant-Modality"] = "internal"
            scope = workspace_scope.bound()
            if scope is not None:
                headers["X-Pheasant-Workspace"] = scope
            principal = workspace_scope.request_principal()
            if principal is not None:
                headers["X-Pheasant-Principal"] = principal
            ticked = time.perf_counter()
            status = None
            try:
                status, reason, data = self._post(target, body, headers, timeout)
                if status >= 400:
                    try:
                        detail = json.loads(data.decode("utf-8")).get("detail")
                    except Exception:  # pragma: no cover - malformed upstream response
                        detail = None
                    if 400 <= status < 500:
                        raise GraphQueryError(
                            f"graph service rejected {operation!r}: {detail or reason}"
                        )
                    last = GraphQueryError(f"HTTP {status} {detail or reason}")
                else:
                    payload = json.loads(data.decode("utf-8"))
                    if not isinstance(payload, dict) or "result" not in payload:
                        raise GraphQueryError("graph service returned an invalid response")
                    return payload["result"]
            except (OSError, TimeoutError, http.client.HTTPException, json.JSONDecodeError) as exc:
                remaining = remaining_seconds()
                if remaining is not None and remaining <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded") from exc
                last = exc
            finally:
                note_internal_hop(
                    f"graph:{operation}", status, (time.perf_counter() - ticked) * 1000.0
                )
            if attempt < retry_count:
                delay = 0.05 * (attempt + 1)
                remaining = remaining_seconds()
                if remaining is not None:
                    if remaining <= 0 or delay >= remaining:
                        if remaining > 0:
                            time.sleep(remaining)
                        raise DeadlineExceeded("assistant request deadline exceeded")
                    delay = min(delay, remaining)
                time.sleep(delay)
        raise GraphQueryError(
            f"graph service at {self.base_url!r} could not answer {operation!r}: {last}"
        ) from last


class RemoteNodeView:
    def __init__(self, graph: RemoteGraph) -> None:
        self.graph = graph

    def get(self, key: str, default: Any = None) -> Any:
        value = self.graph.get_node(key)
        return default if value is None else value

    def __getitem__(self, key: str) -> dict[str, Any]:
        value = self.graph.get_node(key)
        if value is None:
            raise KeyError(key)
        return value

    def __contains__(self, key: str) -> bool:
        return self.graph.get_node(key) is not None


MAX_EDGE_BATCH = 500
MAX_NODE_BATCH = 500


def edges_batch(
    graph: Any, direction: str, node_ids: list[str], exclude_types: set[str]
) -> dict[str, list[list[Any]]]:
    if direction not in {"in", "out"}:
        raise ValueError("direction must be 'in' or 'out'")
    if len(node_ids) > MAX_EDGE_BATCH:
        raise ValueError(f"edges_batch takes at most {MAX_EDGE_BATCH} nodes")
    fetch = graph.in_edges_batch if direction == "in" else graph.out_edges_batch
    answer: dict[str, list[list[Any]]] = {}
    with graph.reading():
        for node_id, entries in fetch([str(n) for n in node_ids]).items():
            rows = []
            for source, target, edge_map in entries:
                values = edge_map.values() if hasattr(edge_map, "values") else edge_map
                types = {str(d.get("type")) for d in values if d and d.get("type")}
                if kept := sorted(types - exclude_types):
                    rows.append([str(source), str(target), kept])
            answer[str(node_id)] = rows
    return answer


def nodes_batch(graph: Any, node_ids: list[str]) -> dict[str, dict[str, Any]]:
    if len(node_ids) > MAX_NODE_BATCH:
        raise ValueError(f"nodes_batch takes at most {MAX_NODE_BATCH} nodes")
    wanted = [str(node_id) for node_id in node_ids]
    prefetch = getattr(graph, "prefetch_nodes", None)
    with graph.reading():
        if callable(prefetch):
            held = prefetch(wanted, materialized=True)
        else:
            held = {node_id: graph.nodes.get(node_id) for node_id in wanted}
        return {str(node_id): dict(attrs) for node_id, attrs in held.items() if attrs is not None}


class RemoteGraph:
    is_remote_graph = True

    def __init__(self, client: GraphQueryClient, *, stats_ttl_seconds: float = 2.0) -> None:
        self.client = client
        self.nodes = RemoteNodeView(self)
        self._stats_ttl = max(0.0, float(stats_ttl_seconds))
        self._stats_value: dict[str, Any] | None = None
        self._stats_at = 0.0
        self._stats_lock = threading.Lock()

    def reading(self):
        return nullcontext()

    def stats(self, *, fresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._stats_lock:
            if (
                not fresh
                and self._stats_value is not None
                and now - self._stats_at <= self._stats_ttl
            ):
                return dict(self._stats_value)
            value = dict(self.client.query("stats"))
            self._stats_value = value
            self._stats_at = now
            return dict(value)

    def ping(self) -> dict[str, Any]:
        try:
            return dict(self.client.query("ping", timeout_seconds=2.0, retries=0) or {})
        except GraphQueryError as exc:
            if "unknown graph operation: ping" not in str(exc):
                raise
        return self.stats(fresh=True)

    def number_of_nodes(self) -> int:
        return int(self.stats().get("total_nodes") or 0)

    def number_of_edges(self) -> int:
        return int(self.stats().get("total_links") or 0)

    def type_counts(self) -> dict[str, int]:
        return {str(k): int(v) for k, v in (self.stats().get("node_types") or {}).items()}

    def __len__(self) -> int:
        return self.number_of_nodes()

    def __contains__(self, node_id: str) -> bool:
        return self.get_node(node_id) is not None

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        value = self.client.query("node", node_id=node_id)
        return dict(value) if isinstance(value, dict) else None

    def remote_search(self, **parameters: Any) -> list[dict[str, Any]]:
        return list(self.client.query("search", **parameters) or [])

    def remote_neighbors(self, **parameters: Any) -> dict[str, Any]:
        return dict(self.client.query("neighbors", **parameters))

    def remote_neighbors_many(
        self,
        node_ids: list[str],
        depth: int = 1,
        max_nodes: int | None = None,
        timeout_seconds: float | None = None,
        retries: int | None = None,
    ) -> list[dict[str, Any]]:
        answers: list[dict[str, Any]] = []
        bound = {"max_nodes": max_nodes} if max_nodes else {}
        for offset in range(0, len(node_ids), 16):
            batch = node_ids[offset : offset + 16]
            try:
                result = self.client.query(
                    "neighbors_many",
                    timeout_seconds=timeout_seconds,
                    retries=retries,
                    node_ids=batch,
                    depth=depth,
                    **bound,
                )
            except GraphQueryError as exc:
                if "unknown graph operation: neighbors_many" not in str(exc):
                    raise
                result = [
                    self.remote_neighbors(node_id=node_id, depth=depth, max_nodes=max_nodes)
                    for node_id in batch
                ]
            if not isinstance(result, list) or len(result) != len(batch):
                raise GraphQueryError("graph service returned an invalid neighbors_many response")
            for node_id, item in zip(batch, result, strict=True):
                if (
                    not isinstance(item, dict)
                    or item.get("node_id") != node_id
                    or not isinstance(item.get("neighbors"), list)
                ):
                    raise GraphQueryError(
                        "graph service returned an invalid neighbors_many response"
                    )
                answers.append(dict(item))
        return answers

    def remote_edges_batch(
        self, direction: str, node_ids: list[str], exclude_types: set[str] | frozenset[str]
    ) -> dict[str, list[list[Any]]] | None:
        answer: dict[str, list[list[Any]]] = {}
        for offset in range(0, len(node_ids), MAX_EDGE_BATCH):
            batch = node_ids[offset : offset + MAX_EDGE_BATCH]
            try:
                result = self.client.query(
                    "edges_batch",
                    direction=direction,
                    node_ids=batch,
                    exclude_types=sorted(exclude_types),
                )
            except GraphQueryError as exc:
                if "unknown graph operation: edges_batch" in str(exc):
                    return None
                raise
            answer.update(result or {})
        return answer

    def remote_nodes(self, node_ids: list[str]) -> dict[str, dict[str, Any]] | None:
        found: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(node_ids), MAX_NODE_BATCH):
            batch = node_ids[offset : offset + MAX_NODE_BATCH]
            try:
                result = self.client.query("nodes_batch", node_ids=batch)
            except GraphQueryError as exc:
                if "unknown graph operation: nodes_batch" in str(exc):
                    return None
                raise
            found.update(result or {})
        return found

    def remote_slice(self, **parameters: Any) -> dict[str, Any]:
        return dict(self.client.query("slice", **parameters))

    def remote_node_link(self, **parameters: Any) -> dict[str, Any]:
        return dict(self.client.query("node_link", **parameters))

    def remote_cytoscape(self) -> dict[str, Any]:
        return dict(self.client.query("cytoscape"))

    def remote_diagnostics(self, top: int = 20, **scope: Any) -> dict[str, Any]:
        return dict(self.client.query("diagnostics", top=top, **scope))

    def remote_path(self, source: str, target: str, max_depth: int = 8) -> dict[str, Any]:
        return dict(self.client.query("path", source=source, target=target, max_depth=max_depth))

    def remote_taxonomy(
        self,
        source: str | None = None,
        path: str | None = None,
        max_nodes: int = 2000,
    ) -> dict[str, Any]:
        return dict(self.client.query("taxonomy", source=source, path=path, max_nodes=max_nodes))

    def remote_facts(self, node_ids: list[str], limit: int = 12) -> list[dict[str, Any]]:
        return list(
            self.client.query(
                "facts",
                timeout_seconds=min(self.client.timeout, 3.0),
                retries=0,
                node_ids=node_ids,
                limit=limit,
            )
            or []
        )

    def remote_figures(self, node_ids: list[str], limit: int = 8) -> list[dict[str, Any]]:
        return list(
            self.client.query(
                "figures",
                timeout_seconds=min(self.client.timeout, 3.0),
                retries=0,
                node_ids=node_ids,
                limit=limit,
            )
            or []
        )

    def remote_okf_index(self, artifact_ids: list[str]) -> dict[str, Any]:
        return dict(
            self.client.query(
                "okf_index",
                timeout_seconds=min(self.client.timeout, 3.0),
                retries=0,
                artifact_ids=artifact_ids,
            )
            or {}
        )

    def remote_memory_coverage(self, artifact_ids: list[str]) -> dict[str, Any]:
        return dict(self.client.query("memory_coverage", artifact_ids=artifact_ids))

    def to_node_link(self) -> dict[str, Any]:
        return self.remote_node_link()


class LiveLocalGraph:
    def __init__(self, getter: Any) -> None:
        self._getter = getter

    @property
    def nodes(self) -> Any:
        return self._getter().nodes

    def __contains__(self, node_id: str) -> bool:
        return node_id in self._getter()

    def __len__(self) -> int:
        return len(self._getter())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._getter(), name)


def graph_for_config(config: Any, local_graph: Any, *, force_local: bool = False) -> Any:
    settings = getattr(config, "graph", None)
    url = str(getattr(settings, "query_service_url", "") or "").strip()
    if force_local or not url:
        return LiveLocalGraph(local_graph) if callable(local_graph) else local_graph
    return RemoteGraph(
        GraphQueryClient(
            url,
            str(getattr(settings, "query_service_token_env", "") or ""),
            float(getattr(settings, "query_service_timeout_seconds", 30.0) or 30.0),
            identity=getattr(getattr(config, "security", None), "service_identity", None),
        )
    )
