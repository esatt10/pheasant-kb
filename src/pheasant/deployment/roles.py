from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    ALL = "all"
    API = "api"
    INDEXER = "indexer"
    GRAPH = "graph"
    WORKER = "worker"
    LOGGER = "logger"


@dataclass(frozen=True)
class RolePolicy:
    role: Role
    runs_watcher: bool
    runs_scheduler: bool
    drains_queue: bool
    indexes_locally: bool
    serves_ui: bool
    refreshes_graph: bool = False
    drains_log_queue: bool = False

    @property
    def name(self) -> str:
        return self.role.value

    @property
    def is_default(self) -> bool:
        return self.role is Role.ALL


POLICIES: dict[Role, RolePolicy] = {
    Role.ALL: RolePolicy(
        role=Role.ALL,
        runs_watcher=True,
        runs_scheduler=True,
        drains_queue=False,
        drains_log_queue=False,
        indexes_locally=True,
        serves_ui=True,
    ),
    Role.API: RolePolicy(
        role=Role.API,
        runs_watcher=False,
        runs_scheduler=False,
        drains_queue=False,
        indexes_locally=False,
        serves_ui=True,
        refreshes_graph=True,
    ),
    Role.INDEXER: RolePolicy(
        role=Role.INDEXER,
        runs_watcher=True,
        runs_scheduler=True,
        drains_queue=True,
        indexes_locally=True,
        serves_ui=False,
    ),
    Role.GRAPH: RolePolicy(
        role=Role.GRAPH,
        runs_watcher=False,
        runs_scheduler=False,
        drains_queue=False,
        indexes_locally=False,
        serves_ui=False,
        refreshes_graph=True,
    ),
    Role.WORKER: RolePolicy(
        role=Role.WORKER,
        runs_watcher=False,
        runs_scheduler=False,
        drains_queue=False,
        indexes_locally=False,
        serves_ui=False,
    ),
    Role.LOGGER: RolePolicy(
        role=Role.LOGGER,
        runs_watcher=False,
        runs_scheduler=False,
        drains_queue=False,
        indexes_locally=False,
        serves_ui=False,
        drains_log_queue=True,
    ),
}


class RoleConfigurationError(ValueError): ...


def resolve_role(config: object, override: str | None = None) -> RolePolicy:
    server = getattr(config, "server", None)
    name = (override or getattr(server, "role", None) or Role.ALL.value).strip().lower()
    try:
        role = Role(name)
    except ValueError as exc:
        valid = ", ".join(item.value for item in Role)
        raise RoleConfigurationError(f"Unknown role {name!r}. Valid roles: {valid}") from exc
    return POLICIES[role]


_MODEL_KEY_ENVS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "VOYAGE_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "AZURE_FOUNDRY_API_KEY",
)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost", "ip6-localhost"})


def _env_value(name: str | None) -> str:
    import os

    return (os.environ.get((name or "").strip(), "") or "").strip()


def _credential_envs(config: object) -> list[tuple[str, str]]:
    def named(path: str, default: str | None = None) -> str | None:
        node: object = config
        for part in path.split("."):
            node = getattr(node, part, None)
            if node is None:
                return default
        return str(node) if isinstance(node, str) else default

    candidates: list[tuple[str | None, str]] = [
        (named("storage.dsn_env"), "the state database"),
        (named("search.embeddings.api_key_env"), "the embedding provider"),
        (named("ingestion.captioner.api_key_env"), "the captioner provider"),
        (named("ingestion.transcriber.api_key_env"), "the transcriber provider"),
        (named("assistant.api_key_env"), "the chat provider"),
        (named("assistant.decisions.api_key_env"), "the decisions provider"),
        (named("security.idp.api_key_env"), "the identity provider"),
        (named("graph.query_service_token_env"), "the internal graph-query API"),
        (named("ingestion.landing_service_token_env"), "the internal landing service"),
        (
            named("security.connections.key_env", "PHEASANT_CREDENTIAL_KEY"),
            "the connected accounts (the key that opens every stored token)",
        ),
    ]
    candidates.extend((name, "a chat provider") for name in _MODEL_KEY_ENVS)
    candidates.extend(
        (name, "an OAuth client the region signs people in with")
        for name in (
            "GITHUB_OAUTH_CLIENT_SECRET",
            "MICROSOFT_OAUTH_CLIENT_SECRET",
            "GITLAB_OAUTH_CLIENT_SECRET",
            "GOOGLE_OAUTH_CLIENT_SECRET",
        )
    )
    seen: set[str] = set()
    ordered: list[tuple[str, str]] = []
    for name, reason in candidates:
        key = (name or "").strip()
        if key and key not in seen:
            seen.add(key)
            ordered.append((key, reason))
    return ordered


def _validate_worker_surface(config: object) -> None:
    sources = getattr(config, "sources", None) or []
    if sources:
        names = ", ".join(str(getattr(item, "name", item)) for item in list(sources)[:3])
        raise RoleConfigurationError(
            f"role 'worker' resolves {len(sources)} source(s) ({names}...). A worker never "
            "lists or reads a source; the indexer does that and sends it the bytes. A "
            "non-empty sources list means this process is running the indexer's config."
        )
    for name, reason in _credential_envs(config):
        if _env_value(name):
            raise RoleConfigurationError(
                f"role 'worker' holds {name}, the credential for {reason}. A worker is the "
                "least-trusted tier in the fleet and needs none of it: give the worker "
                "service its own `environment:` block rather than the shared anchor (or its "
                "own Secret, in Kubernetes), and unset this variable for this process."
            )


def _validate_boundary_tokens(config: object) -> None:
    concurrency = getattr(getattr(config, "sync", None), "concurrency", None)
    worker_env = str(getattr(concurrency, "remote_worker_token_env", "") or "")
    if not worker_env:
        return
    ingestion = getattr(config, "ingestion", None)
    guarded = [
        (
            "graph.query_service_token_env",
            str(getattr(getattr(config, "graph", None), "query_service_token_env", "") or ""),
            "the internal graph-query API, which serves the whole graph",
        ),
        (
            "ingestion.landing_service_token_env",
            str(getattr(ingestion, "landing_service_token_env", "") or ""),
            "the internal landing service, which puts bytes into the corpus",
        ),
    ]
    for setting, env_name, capability in guarded:
        if not env_name:
            continue
        if env_name.strip() == worker_env.strip():
            raise RoleConfigurationError(
                f"{setting} and sync.concurrency.remote_worker_token_env both name "
                f"{env_name!r}. Those are two trust boundaries — a worker holds the second by "
                f"necessity — so one variable means any worker also holds the credential for "
                f"{capability}. Give them separate names."
            )
        token, worker_token = _env_value(env_name), _env_value(worker_env)
        if token and worker_token and token == worker_token:
            raise RoleConfigurationError(
                f"{env_name} and {worker_env} resolve to the same value. Those are two trust "
                "boundaries: workers hold the indexing token by necessity, so sharing it hands "
                f"every worker the credential for {capability}. Generate a second random value "
                "for one of them."
            )


def _validate_serving_exposure(policy: RolePolicy, config: object) -> None:
    if policy.role is Role.ALL:
        return
    server = getattr(config, "server", None)
    host = str(getattr(server, "host", "") or "").strip()
    if not host or host in _LOOPBACK_HOSTS:
        return
    if not getattr(getattr(server, "api", None), "enabled", True):
        return
    auth = getattr(getattr(config, "security", None), "api_auth", None)
    if getattr(auth, "behind_authenticating_proxy", False):
        return
    token_env = str(getattr(auth, "token_env", "") or "")
    if _env_value(token_env):
        return
    if any(_env_value(name) for name in (getattr(auth, "role_tokens", {}) or {})):
        return
    entra = getattr(getattr(config, "security", None), "entra", None)
    if (
        getattr(entra, "enabled", False)
        and getattr(entra, "tenant_id", "")
        and getattr(entra, "client_id", "")
    ):
        return
    raise RoleConfigurationError(
        f"role {policy.name!r} binds {host}, which other machines can reach, and nothing "
        "authenticates it: this API can register a source over any allow-listed path and "
        f"read what it finds. Set {token_env or 'security.api_auth.token_env'} to a random "
        "value on every serving replica, or — if an ingress already authenticates callers — "
        "set security.api_auth.behind_authenticating_proxy: true to say so. A process that "
        "serves no knowledge-base API at all (server.api.enabled: false, as the preparation "
        "workers use) needs neither."
    )


def _validate_destinations(config: object) -> None:
    from pheasant.security import destinations

    outbound = getattr(getattr(config, "security", None), "outbound", None)
    if getattr(outbound, "mode", "open") != "listed":
        return
    refused = [
        item for item in destinations.unexpected(config) if item.capability != destinations.OPTIONAL
    ]
    if refused:
        named = "; ".join(
            f"{item.capability} calls {item.host} ({item.setting})" for item in refused
        )
        raise RoleConfigurationError(
            "security.outbound.mode is 'listed' and this configuration calls destinations that "
            f"are neither local nor listed: {named}. Point them at your own servers, turn them "
            "off, or add the hosts to security.outbound.allow."
        )
    destinations.enforce(config)


def validate_role(policy: RolePolicy, config: object, *, serves_http: bool = True) -> None:
    if policy.role is Role.API:
        queue = getattr(getattr(config, "sync", None), "queue", None)
        if not getattr(queue, "enabled", False):
            raise RoleConfigurationError(
                "role 'api' publishes index work instead of running it, so it needs "
                "sync.queue.enabled: true and an indexer draining the same queue. "
                "Without that, every sync request would be accepted and never run."
            )
    if policy.role is Role.LOGGER:
        interactions = getattr(getattr(config, "observability", None), "interactions", None)
        if not getattr(interactions, "enabled", False):
            raise RoleConfigurationError(
                "role 'logger' drains the observation log queue, so it needs "
                "observability.interactions.enabled: true. Without that there is "
                "nothing to drain and the process would idle forever while "
                "reporting itself healthy."
            )
        if not getattr(getattr(interactions, "queue", None), "enabled", False):
            raise RoleConfigurationError(
                "role 'logger' needs observability.interactions.queue.enabled: true. "
                "With the queue off, whichever process observed a call also writes "
                "it, so a separate log tier would have no work to claim."
            )
    if policy.role is Role.WORKER:
        _validate_worker_surface(config)
    else:
        _validate_boundary_tokens(config)
    if serves_http:
        _validate_serving_exposure(policy, config)
    _validate_destinations(config)


def describe(policy: RolePolicy) -> dict[str, object]:
    return {
        "role": policy.name,
        "watcher": policy.runs_watcher,
        "scheduler": policy.runs_scheduler,
        "drains_queue": policy.drains_queue,
        "drains_log_queue": policy.drains_log_queue,
        "indexes_locally": policy.indexes_locally,
        "refreshes_graph": policy.refreshes_graph,
    }
