from __future__ import annotations

import ipaddress
import os
import socket
import sys
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

OPTIONAL = "speech"
LOCAL_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".svc", ".home.arpa")
MODEL_DEFAULTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
}
REMOTE_SOURCES = frozenset({"gdrive", "sharepoint", "exa_webset"})
SOURCE_HOSTS = {
    "gdrive": "www.googleapis.com",
    "sharepoint": "graph.microsoft.com",
    "exa_webset": "api.exa.ai",
}


@dataclass(frozen=True)
class Destination:
    capability: str
    host: str
    setting: str
    model: str | None = None


class UnexpectedDestination(OSError):
    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} is not a destination this region may call: security.outbound.mode is "
            "'listed', so add it to security.outbound.allow if the call is meant"
        )
        self.host = host


def host_of(address: str | None) -> str:
    value = str(address or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "//" + value
    try:
        return (urlsplit(value).hostname or "").lower()
    except ValueError:
        return ""


def is_local(host: str) -> bool:
    name = host.strip("[]").rstrip(".").lower()
    if not name or name == "localhost" or name.endswith(LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(name.split("%")[0])
    except ValueError:
        return "." not in name
    return address.is_loopback or address.is_private or address.is_link_local


def allowed(host: str, allow: Iterable[str]) -> bool:
    name = host.strip("[]").rstrip(".").lower()
    if is_local(name):
        return True
    for entry in allow:
        if name == entry or (entry.startswith("*.") and name.endswith(entry[1:])):
            return True
    return False


def _model(capability: str, settings: Any, setting: str, provider: str) -> Destination:
    address = getattr(settings, "base_url", None) or MODEL_DEFAULTS.get(provider, "")
    return Destination(capability, host_of(address), setting, getattr(settings, "model", None))


def _assistant(config: Any) -> list[Destination]:
    from pheasant.assistant.reranking import from_config as reranker_from

    assistant = config.assistant
    provider = str(assistant.provider or "auto")
    found: list[Destination] = []
    if not assistant.enabled:
        return found
    if provider == "auto":
        found += [
            Destination("answers", host_of(address), f"assistant.provider: auto ({name})")
            for name, address in MODEL_DEFAULTS.items()
        ]
    elif provider != "none":
        found.append(_model("answers", assistant, "assistant.base_url", provider))
    if provider != "none" and assistant.decisions.mode != "off":
        address = getattr(assistant.decisions, "base_url", None) or getattr(
            assistant, "base_url", None
        )
        found.append(
            Destination(
                "judgements",
                host_of(address or MODEL_DEFAULTS["openai"]),
                "assistant.decisions.mode",
                getattr(assistant.decisions, "model", None),
            )
        )
    reranker = reranker_from(config)
    if reranker is not None:
        found.append(
            Destination(
                "reranking",
                host_of(reranker.base_url),
                "assistant.reranker.mode",
                reranker.model,
            )
        )
    if provider != "none" and assistant.voice.enabled:
        address = assistant.voice.base_url or getattr(assistant, "base_url", None)
        found.append(
            Destination(
                "dictation",
                host_of(address or MODEL_DEFAULTS["openai"]),
                "assistant.voice.enabled",
                assistant.voice.model,
            )
        )
    speech = assistant.speech
    if speech.enabled and (speech.base_url or os.environ.get(speech.key_env)):
        found.append(
            Destination(OPTIONAL, host_of(speech.address), "assistant.speech", speech.model_name)
        )
    if str(assistant.web.mode) != "off":
        address = assistant.web.search_url or os.environ.get("PHEASANT_WEB_SEARCH_URL")
        found.append(Destination("web search", host_of(address), "assistant.web.search_url"))
        found.append(Destination("web pages", "*", "assistant.web.mode"))
    return found


def _catalog(config: Any) -> list[Destination]:
    models = getattr(config, "models", None)
    if models is None:
        return []
    found = [
        _model(f"answers ({entry.id})", entry, "models.chat", entry.provider)
        for entry in models.chat
    ]
    found += [
        _model(f"judgements ({entry.id})", entry, "models.decisions", "openai")
        for entry in models.decisions
    ]
    found += [
        _model(f"embeddings ({entry.id})", entry, "models.embeddings", "openai")
        for entry in models.embeddings
    ]
    return found


def _sources(config: Any) -> list[Destination]:
    found: list[Destination] = []
    for source in config.sources:
        kind = str(getattr(source.type, "value", source.type))
        setting = f"sources: {source.name}"
        addresses = [str(url) for url in (getattr(source, "urls", None) or [])]
        clone = getattr(getattr(source, "repo", None), "clone_url", None)
        if clone:
            addresses.append(str(clone))
        hosts = {host_of(address) for address in addresses}
        if kind in REMOTE_SOURCES:
            hosts.add(SOURCE_HOSTS[kind])
        found += [Destination(f"source {kind}", host, setting) for host in sorted(hosts) if host]
    return found


def _identity(config: Any) -> list[Destination]:
    entra = config.security.entra
    if not getattr(entra, "enabled", False):
        return []
    found = []
    for at, tenant in enumerate(entra.home_tenants()):
        host = host_of(tenant) if tenant.startswith("https://") else "login.microsoftonline.com"
        setting = "other_providers" if at else "tenant_id"
        found.append(Destination("sign-in", host, f"security.entra.{setting}"))
    return found


def _services(config: Any) -> list[Destination]:
    found: list[Destination] = []
    dsn = os.environ.get(str(config.storage.dsn_env or ""))
    if dsn and "://" in dsn:
        found.append(Destination("state store", host_of(dsn), "storage.dsn_env"))
    queue = config.sync.queue
    if queue.enabled:
        found += [
            Destination("queue", host_of(server), "sync.queue.nats_servers")
            for server in queue.nats_servers
        ]
    return found


def inventory(config: Any) -> list[Destination]:
    found = (
        _services(config)
        + _assistant(config)
        + _catalog(config)
        + _sources(config)
        + _identity(config)
    )
    embeddings = config.search.embeddings
    if embeddings.enabled and embeddings.provider != "stub":
        found.append(_model("embeddings", embeddings, "search.embeddings.base_url", "openai"))
    for capability, name in (("image captions", "captioner"), ("transcription", "transcriber")):
        settings = getattr(config.ingestion, name)
        if settings.provider != "stub":
            found.append(_model(capability, settings, f"ingestion.{name}.base_url", "openai"))
    endpoint = config.observability.otlp_endpoint or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        found.append(Destination("telemetry", host_of(endpoint), "observability.otlp_endpoint"))
    if os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        found.append(
            Destination(
                "telemetry",
                "applicationinsights.azure.com",
                "APPLICATIONINSIGHTS_CONNECTION_STRING",
            )
        )
    return found


def unexpected(config: Any, allow: Iterable[str] = ()) -> list[Destination]:
    permitted = [*config.security.outbound.allow, *(entry.lower() for entry in allow)]
    return [item for item in inventory(config) if not allowed(item.host, permitted)]


def report(config: Any, allow: Iterable[str] = ()) -> dict[str, Any]:
    refused = {(item.capability, item.host) for item in unexpected(config, allow)}
    return {
        "mode": config.security.outbound.mode,
        "destinations": [
            {
                **asdict(item),
                "local": is_local(item.host),
                "allowed": (item.capability, item.host) not in refused,
            }
            for item in inventory(config)
        ],
        "unexpected": len(refused),
    }


class _Wall:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.installed = False
        self.allow: tuple[str, ...] | None = None
        self.addresses: set[str] = set()
        self.refused: list[str] = []

    def hook(self, event: str, args: tuple[Any, ...]) -> None:
        allow = self.allow
        if allow is None:
            return
        if event == "socket.getaddrinfo":
            self.check(_text(args[0]), allow, named=True)
        elif event == "socket.connect":
            address = args[1]
            if isinstance(address, tuple) and address:
                self.check(_text(address[0]), allow, named=False)

    def check(self, host: str, allow: tuple[str, ...], *, named: bool) -> None:
        if allowed(host, allow) or (not named and host in self.addresses):
            return
        self.refused.append(host)
        del self.refused[:-50]
        raise UnexpectedDestination(host)


def _text(value: Any) -> str:
    return value.decode("ascii", "replace") if isinstance(value, bytes) else str(value or "")


WALL = _Wall()


def _remember(real: Any) -> Any:
    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        answer = real(host, *args, **kwargs)
        if WALL.allow is not None:
            WALL.addresses |= {str(item[4][0]) for item in answer}
        return answer

    return getaddrinfo


def guard(address: str | None) -> None:
    allow = WALL.allow
    host = host_of(address)
    if allow is not None and host:
        WALL.check(host, allow, named=True)


def enforce(config: Any) -> bool:
    settings = config.security.outbound
    if settings.mode != "listed":
        WALL.allow = None
        return False
    allow = tuple(settings.allow)
    with WALL.lock:
        if not WALL.installed:
            socket.getaddrinfo = _remember(socket.getaddrinfo)
            sys.addaudithook(WALL.hook)
            WALL.installed = True
        WALL.allow = allow
    return True


def run(args: Any) -> int:
    import json

    from pheasant.config.loader import load_config

    found = report(load_config(args.config), args.allow)
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        for item in found["destinations"]:
            verdict = "local" if item["local"] else "allowed" if item["allowed"] else "UNEXPECTED"
            model = f" [{item['model']}]" if item["model"] else ""
            print(f"{verdict:<11}{item['capability']}{model}: {item['host']} ({item['setting']})")
        print(f"{found['unexpected']} unexpected of {len(found['destinations'])} destination(s)")
    return 1 if found["unexpected"] else 0


def configure(parser: Any) -> None:
    parser.add_argument("--config", "-c", default="pheasant.yaml")
    parser.add_argument("--allow", action="append", default=[], metavar="HOST")
    parser.add_argument("--json", action="store_true")
