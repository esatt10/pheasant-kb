from __future__ import annotations

import inspect
import logging
import re
import threading
from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Iterable, Mapping
from contextvars import copy_context
from copy import deepcopy
from dataclasses import dataclass, field
from functools import cache, wraps
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any

from pheasant.stage_clock import cut_off, stage

if TYPE_CHECKING:
    from fastapi import FastAPI

    from pheasant.config.schema import SourceConfig
    from pheasant.persistence.state_store import StateStore
    from pheasant.sync.connectors import SourceConnector
    from pheasant.upkeep.registry import ExtensionUpkeep

API_VERSION = 1
ENTRY_POINT = "pheasant.extensions"
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Provenance:
    node_type: str
    id_prefix: str

    def node_id(self, artifact_id: str, reference: str) -> str:
        return f"{self.id_prefix}:{artifact_id}:{reference}"


@dataclass(frozen=True)
class SourceContribution:
    type: str
    label: str
    description: str
    connector: Callable[[SourceConfig, StateStore], SourceConnector]
    registration_help: str
    legacy_settings_key: str | None = None
    provenance: Provenance | None = None
    public_sync_details: tuple[str, ...] = ()


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    configure: Callable[[ArgumentParser], None]
    run: Callable[[Namespace], int]


@dataclass(frozen=True)
class ChatCommand:
    name: str
    summary: str
    example: str
    run: Callable[[Any, ChatCommandRequest], Mapping[str, Any]]
    aliases: tuple[str, ...] = ()
    private: bool = False
    redirect: Callable[[Any, str], Mapping[str, Any] | None] | None = None


@dataclass(frozen=True)
class ChatCommandRequest:
    text: str
    keyword: str
    principal: str | None = None
    principal_groups: tuple[str, ...] = ()
    knowledge_base: str | None = None
    conversation_id: str | None = None
    channel: str | None = None
    source_name: str | None = None
    source_names: tuple[str, ...] = ()
    current_document: str | None = None
    current_directory: str | None = None


@dataclass(frozen=True)
class Skill:
    name: str
    package: str
    resource: str

    def read(self) -> str:
        from importlib.resources import files

        return files(self.package).joinpath(self.resource).read_text(encoding="utf-8")


MCP_PROFILES = frozenset({"agent", "work"})


@dataclass(frozen=True)
class BackgroundContext:
    config: Any
    config_path: str
    engine: Any
    role: str
    indexes_locally: bool


@dataclass(frozen=True)
class SearchFilter:
    name: str
    annotation: Any


@dataclass(frozen=True)
class Places:
    reachable: Callable[[Any, str], Iterable[Mapping[str, Any]]]
    post: Callable[[Any, str, str], None]
    people: Callable[[Any, str], int | None] | None = None


@dataclass(frozen=True)
class Corrector:
    about: Callable[[Any, str, str, str], Mapping[str, Any] | None]
    find: Callable[[Any, str, str], Iterable[tuple[str, str]]]
    check: Callable[[Any, str, Mapping[str, Any], Any], Mapping[str, Any]]
    change: Callable[[Any, str, Mapping[str, Any], Any], None]


@dataclass(frozen=True)
class ChatAction:
    name: str
    does: str
    fields: tuple[str, ...]
    fields_said: str
    settle: Callable[[Any, str, Mapping[str, str]], Mapping[str, Any]]
    card: Callable[[Any, str, Mapping[str, Any]], Mapping[str, Any]]
    run: Callable[[Any, str, Mapping[str, Any]], str | Mapping[str, Any]]
    level: int = 4
    right: str = "sources.manage"
    undo: str = ""
    example: str = ""
    area: str = ""
    back: Callable[[Any, str, Mapping[str, Any]], Mapping[str, Any] | None] | None = None
    plain: bool = True
    covers: tuple[str, ...] = ()
    whole: bool = False
    cost: str = ""
    schedulable: bool = True
    follow: Callable[[Any, str, Mapping[str, Any]], Mapping[str, Any]] | None = None


@dataclass(frozen=True)
class ReadyTask:
    title: str
    ask: str
    about: str = ""


@dataclass(frozen=True)
class PageItem:
    name: str
    values: Mapping[str, Any] = field(default_factory=dict)
    says: str = ""
    sources: tuple[str, ...] = ()
    folder: str = ""
    marks: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PageOffer:
    label: str
    say: str = ""
    steps: tuple[Mapping[str, Any], ...] = ()
    begin: str = ""
    mark: str = ""


@dataclass(frozen=True)
class PageKind:
    name: str
    label: str
    key: str
    find: Callable[[Any, str, str], PageItem | None]
    offers: tuple[PageOffer, ...] = ()
    also: tuple[str, ...] = ()

    def takes(self, key: str) -> bool:
        return key == self.key or key in self.also


@dataclass(frozen=True)
class PageGroup:
    name: str
    label: str
    kind: str
    every: Callable[[Any, str], Iterable[PageItem]]


@dataclass(frozen=True)
class PageTab:
    name: str
    label: str
    areas: tuple[str, ...] = ()
    kinds: tuple[PageKind, ...] = ()
    groups: tuple[PageGroup, ...] = ()
    offers: tuple[PageOffer, ...] = ()


@dataclass(frozen=True)
class ReadySet:
    name: str
    title: str
    about: str
    tab: str
    steps: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class Extension:
    id: str
    api_version: int
    register_http: Callable[[FastAPI, Any], None] | None = None
    http_permissions: Mapping[tuple[str, str], str] = field(default_factory=dict)
    register_mcp: Callable[[Any, Any, Any], None] | None = None
    mcp_permissions: Mapping[str, str] = field(default_factory=dict)
    sources: tuple[SourceContribution, ...] = ()
    commands: tuple[Command, ...] = ()
    migrations: tuple[tuple[str, ...], ...] = ()
    ui_routes: tuple[str, ...] = ()
    chat_commands: tuple[ChatCommand, ...] = ()
    telemetry: Callable[[Any, float], Mapping[str, Any]] | None = None
    mcp_profiles: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    mcp_reads: tuple[str, ...] = ()
    skills: tuple[Skill, ...] = ()
    brief: Callable[[Any, Any], Iterable[Mapping[str, Any]]] | None = None
    activity: Callable[[Any, str | None, int], Iterable[Mapping[str, Any]]] | None = None
    background: Callable[[BackgroundContext], Any] | None = None
    clear_activity: Callable[[Any, str | None, str | None], int] | None = None
    entity_seeds: Callable[[Any, str], Iterable[Mapping[str, Any]]] | None = None
    page_renderer: Callable[[], Callable[[str], tuple[str, str, str]] | None] | None = None
    public_paths: tuple[str, ...] = ()
    owns_sources: bool = False
    upkeep: ExtensionUpkeep | None = None
    search_filters: tuple[SearchFilter, ...] = ()
    search_within: Callable[[Any, Mapping[str, Any]], Any] | None = None
    budget_seconds: float = 2.0
    passage_labels: Callable[[Any, list[dict[str, Any]]], None] | None = None
    owner_agent: Any = None
    places: Places | None = None
    ready_tasks: tuple[ReadyTask, ...] = ()
    corrector: Corrector | None = None
    chat_actions: tuple[ChatAction, ...] = ()
    person_only: Mapping[str, str] = field(default_factory=dict)
    private_operations: tuple[str, ...] = ()
    private_tables: Mapping[str, str] = field(default_factory=dict)
    hit_annotations: Callable[[Any, list[dict[str, Any]]], None] | None = None
    search_arms: Mapping[str, Callable[[Any, str, int], list[dict[str, Any]]]] = field(
        default_factory=dict
    )
    page_tabs: tuple[PageTab, ...] = ()
    sets: tuple[ReadySet, ...] = ()


def changes_of(extension: Extension) -> set[str]:
    routes = {f"{verb} {path}" for verb, path in extension.http_permissions if verb != "GET"}
    return routes | (set(extension.mcp_permissions) - set(extension.mcp_reads))


def undeclared_changes(extension: Extension) -> list[str]:
    covered = {one for action in extension.chat_actions for one in action.covers}
    known = changes_of(extension)
    stale = sorted((covered | set(extension.person_only)) - known)
    return sorted(known - covered - set(extension.person_only)) + [
        f"{one} (not one of its routes or tools)" for one in stale
    ]


@cache
def installed_extensions() -> tuple[Extension, ...]:
    entries = sorted(entry_points(group=ENTRY_POINT), key=lambda entry: entry.name)
    found = []
    for entry in entries:
        extension = entry.load()()
        if (
            not isinstance(extension, Extension)
            or extension.id != entry.name
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", extension.id)
            or extension.api_version != API_VERSION
        ):
            raise RuntimeError(f"Invalid or incompatible Pheasant extension: {entry.name}")
        if any(not re.fullmatch(r"(/[a-z][a-z0-9-]*)+", path) for path in extension.ui_routes):
            raise RuntimeError(f"Invalid UI route declared by extension {extension.id}")
        if any(
            not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", name)
            for command in extension.chat_commands
            for name in (command.name, *command.aliases)
        ):
            raise RuntimeError(f"Invalid chat keyword declared by extension {extension.id}")
        unknown = sorted(set(extension.mcp_reads) - set(extension.mcp_permissions))
        if unknown:
            raise RuntimeError(f"{extension.id} marks tools it does not serve: {unknown}")
        for profile, names in extension.mcp_profiles.items():
            if profile not in MCP_PROFILES:
                raise RuntimeError(f"Unknown MCP profile {profile!r} declared by {extension.id}")
            foreign = sorted(set(names) - set(extension.mcp_permissions))
            if foreign:
                raise RuntimeError(
                    f"MCP profile {profile!r} of {extension.id} names tools it does not "
                    f"declare: {foreign}"
                )
        declared = {path for _method, path in extension.http_permissions}
        if any(
            not path.startswith(f"/{extension.id}/") or path not in declared
            for path in extension.public_paths
        ):
            raise RuntimeError(f"Invalid public route declared by extension {extension.id}")
        if any(not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", skill.name) for skill in extension.skills):
            raise RuntimeError(f"Invalid skill name declared by extension {extension.id}")
        _unique((skill.name for skill in extension.skills), f"skill of {extension.id}")
        if undeclared := undeclared_changes(extension):
            raise RuntimeError(
                f"{extension.id} changes something the agent has no action for: {undeclared}. "
                "Add a chat action that covers it, or a person_only reason."
            )
        found.append(extension)
    _unique((extension.id for extension in found), "ID")
    _unique((source.type for extension in found for source in extension.sources), "source type")
    _unique((command.name for extension in found for command in extension.commands), "command")
    _unique((path for extension in found for path in extension.ui_routes), "UI route")
    _unique(
        (
            name
            for extension in found
            for command in extension.chat_commands
            for name in (command.name, *command.aliases)
        ),
        "chat keyword",
    )
    _unique((f.name for extension in found for f in extension.search_filters), "search filter")
    return tuple(found)


@cache
def search_filters() -> tuple[SearchFilter, ...]:
    return tuple(f for extension in installed_extensions() for f in extension.search_filters)


def take_search_filters(data: Any) -> Any:
    names = {f.name for f in search_filters()}
    if not names or not isinstance(data, dict):
        return data
    given = {k: v for k, v in data.items() if k in names and v not in (None, "", [])}
    if not given:
        return data
    rest = {k: v for k, v in data.items() if k not in names}
    return {**rest, "filters": {**(data.get("filters") or {}), **given}}


def with_search_filters(fn: Callable[..., Any]) -> Callable[..., Any]:
    signature = inspect.signature(fn, eval_str=True)
    kept = [p for p in signature.parameters.values() if p.name != "filters"]
    offered = search_filters()
    added = [
        inspect.Parameter(
            f.name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None, annotation=f.annotation
        )
        for f in offered
    ]

    @wraps(fn)
    def call(*args: Any, **kwargs: Any) -> Any:
        held = dict(call.__signature__.bind(*args, **kwargs).arguments)
        given = {f.name: held.pop(f.name, None) for f in offered}
        chosen = {k: v for k, v in given.items() if v not in (None, "", [])}
        return fn(**held, **({"filters": chosen} if chosen else {}))

    call.__signature__ = signature.replace(parameters=[*kept, *added])
    call.__annotations__ = {
        **{p.name: p.annotation for p in call.__signature__.parameters.values()},
        "return": signature.return_annotation,
    }
    return call


def search_within(context: Any, given: Mapping[str, Any] | None) -> Any:
    if not given:
        return None
    for extension in installed_extensions():
        names = {f.name for f in extension.search_filters}
        mine = {k: v for k, v in given.items() if k in names}
        if mine and extension.search_within is not None:
            return extension.search_within(context, mine)
    return None


def _in_budget(extension: Extension, hook: Callable[..., Any], *given: Any) -> Any:
    done = threading.Event()
    kept: dict[str, Any] = {}

    def run() -> None:
        try:
            kept["found"] = hook(*given)
        except Exception as exc:
            kept["failed"] = exc
        finally:
            done.set()

    with stage(f"ext:{extension.id}"):
        threading.Thread(
            target=copy_context().run, args=(run,), name=f"ext-{extension.id}", daemon=True
        ).start()
        if not done.wait(extension.budget_seconds):
            cut_off()
            raise TimeoutError(f"{extension.id} took over {extension.budget_seconds:g} s")
    if "failed" in kept:
        raise kept["failed"]
    return kept.get("found")


def _change_hits(field_name: str, given: Any, hits: list[dict[str, Any]]) -> None:
    for extension in installed_extensions():
        hook = getattr(extension, field_name)
        if hook is None:
            continue
        changed = deepcopy(hits)
        try:
            _in_budget(extension, hook, given, changed)
        except Exception:
            _LOG.warning("%s of %s failed", field_name, extension.id, exc_info=True)
            continue
        for hit, new in zip(hits, changed, strict=True):
            hit.clear()
            hit.update(new)


def label_passages(state: Any, hits: list[dict[str, Any]]) -> None:
    if hits and state is not None:
        _change_hits("passage_labels", state, hits)


def annotate_hits(context: Any, hits: list[dict[str, Any]]) -> None:
    if hits:
        _change_hits("hit_annotations", context, hits)


def search_arm_hits(context: Any, arm: str, query: str, limit: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for extension in installed_extensions():
        hook = extension.search_arms.get(arm)
        if hook is None:
            continue
        try:
            found.extend(_in_budget(extension, hook, context, query, limit) or ())
        except Exception:
            _LOG.warning("search arm %s of %s failed", arm, extension.id, exc_info=True)
    return found


def _unique(values, label: str) -> None:
    seen = set()
    for value in values:
        if value in seen:
            raise RuntimeError(f"Duplicate Pheasant extension {label}: {value}")
        seen.add(value)


@cache
def extension_sources() -> dict[str, SourceContribution]:
    from pheasant.config.schema import SourceType

    sources = {
        source.type: source for extension in installed_extensions() for source in extension.sources
    }
    collision = sources.keys() & {kind.value for kind in SourceType}
    if collision:
        raise RuntimeError(f"Extensions cannot replace built-in sources: {sorted(collision)}")
    return sources


def wiki_subjects(state: Any, kb_id: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for extension in installed_extensions():
        hook = getattr(extension, "entity_seeds", None)
        if hook is None:
            continue
        try:
            seeds = list(hook(state, kb_id) or ())
        except Exception:
            _LOG.warning("extension %s named no subjects", extension.id, exc_info=True)
            continue
        for seed in seeds:
            for name in (seed.get("label"), *(seed.get("names") or ())):
                if name:
                    found[str(name)] = str(seed.get("id") or "")
    return found


def page_renderer() -> Callable[[str], tuple[str, str, str]] | None:
    for extension in installed_extensions():
        factory = getattr(extension, "page_renderer", None)
        if factory is None:
            continue
        try:
            render = factory()
        except Exception:  # noqa: BLE001 - a broken renderer reads as none
            continue
        if render is not None:
            return render
    return None


@cache
def extension_chat_commands() -> dict[str, tuple[str, ChatCommand]]:
    return {
        name: (extension.id, command)
        for extension in installed_extensions()
        for command in extension.chat_commands
        for name in (command.name, *command.aliases)
    }


def owner_agent(context: Any, endpoint: str) -> tuple[Any, dict[str, Any]] | None:
    for extension in installed_extensions():
        if extension.owner_agent is None:
            continue
        found = extension.owner_agent.serves(context, endpoint)
        if found is not None:
            return extension.owner_agent, found
    return None


@cache
def extension_ui_routes() -> frozenset[str]:
    return frozenset(path for extension in installed_extensions() for path in extension.ui_routes)


@cache
def extension_private_operations() -> tuple[str, ...]:
    return tuple(o for extension in installed_extensions() for o in extension.private_operations)


@cache
def extension_public_paths() -> frozenset[str]:
    return frozenset(
        path for extension in installed_extensions() for path in extension.public_paths
    )


@cache
def extension_owned_prefixes() -> tuple[str, ...]:
    return tuple(
        f"/{extension.id}/" for extension in installed_extensions() if extension.owns_sources
    )


@cache
def extension_owned_tools() -> dict[str, str]:
    return {
        tool: permission
        for extension in installed_extensions()
        if extension.owns_sources
        for tool, permission in extension.mcp_permissions.items()
    }


@cache
def extension_provenance_types() -> frozenset[str]:
    return frozenset(
        source.provenance.node_type for source in extension_sources().values() if source.provenance
    )


def source_settings(data: dict, source: SourceContribution) -> dict | None:
    if data.get("extension_settings") is not None:
        return data["extension_settings"]
    return data.get(source.legacy_settings_key) if source.legacy_settings_key else None


def extension_permissions(surface: str, core: Mapping) -> dict:
    from pheasant.security.authorization import ROLE_PERMISSIONS

    valid = frozenset().union(*ROLE_PERMISSIONS.values())
    result = dict(core)
    for extension in installed_extensions():
        for address, permission in getattr(extension, f"{surface}_permissions").items():
            if address in result or permission not in valid:
                raise RuntimeError(f"Invalid {surface} permission in {extension.id}: {address}")
            result[address] = permission
    return result
