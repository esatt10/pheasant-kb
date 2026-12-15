"""Version 1 of the installed Pheasant extension contract."""

from __future__ import annotations

import re
from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from pheasant.config.schema import SourceConfig
    from pheasant.persistence.state_store import StateStore
    from pheasant.sync.connectors import SourceConnector

API_VERSION = 1
ENTRY_POINT = "pheasant.extensions"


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
    """A first-word chat keyword an extension answers (``@harness …``).

    The chat reads it like ``@remove``: only as the message's first word, with
    no search, no history rewrite and no model call on Pheasant's side. ``run``
    is called with the region's service context and a
    :class:`ChatCommandRequest`, and returns a mapping with ``text`` (Markdown,
    the answer shown to the reader) and anything else the extension wants the
    caller to have, carried on the answer as ``extension``. A refusal is
    answered, not raised: an extension raising ``ValueError`` has its message
    shown as the answer.
    """

    name: str
    summary: str
    example: str
    run: Callable[[Any, ChatCommandRequest], Mapping[str, Any]]
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChatCommandRequest:
    """What the chat knows when a command is asked: the words after it and where."""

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
    """A how-to guide an extension serves to MCP clients as a resource.

    ``resource`` is a path inside ``package`` (read with
    :mod:`importlib.resources`), so the guide ships in the extension's own
    wheel. It is served as ``skill://<extension id>/<name>/SKILL.md``, and
    its frontmatter ``description`` is what a client lists, as for the
    repository's own skills (``.agents/skills``).
    """

    name: str
    package: str
    resource: str

    def read(self) -> str:
        from importlib.resources import files

        return files(self.package).joinpath(self.resource).read_text(encoding="utf-8")


#: The MCP profiles an extension may add its tools to. Core owns the names:
#: ``agent`` is ``/mcp/agent``; an extension's own URL, ``/mcp/<id>``, is
#: derived from its id and needs no entry.
MCP_PROFILES = frozenset({"agent"})


@dataclass(frozen=True)
class BackgroundContext:
    """What an extension's background service is started with (``Extension.background``)."""

    config: Any
    config_path: str
    engine: Any
    role: str
    #: Whether this process writes committed state (``all``, ``indexer``).
    indexes_locally: bool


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
    # Each immutable tuple is one transactional migration, numbered from one.
    migrations: tuple[tuple[str, ...], ...] = ()
    ui_routes: tuple[str, ...] = ()
    chat_commands: tuple[ChatCommand, ...] = ()
    #: What the extension tells an operator about its telemetry, for the Admin
    #: page's Telemetry tab (``services/telemetry_status.py``). Called with the
    #: region's service context and a window in hours; returns a mapping with
    #: ``label``, ``admin_tab`` (the id of its own Admin tab, if any),
    #: ``headline`` (``[{"label", "value", "note"}]``), ``signals``
    #: (``[{"kind", "name", "detail"}]``: span names, metric prefixes, log
    #: loggers) and ``queries`` (``[{"label", "kql"}]``). Optional; a failure is
    #: shown on that extension's row and never fails the tab.
    telemetry: Callable[[Any, float], Mapping[str, Any]] | None = None
    #: Which of its own MCP tools join a core profile (``{"agent": (...)}``):
    #: the tools an agent connecting ``/mcp/agent`` gets from this extension.
    #: Every installed extension with MCP tools is also served at
    #: ``/mcp/<id>`` without an entry here (``mcp_server/profiles.py``).
    mcp_profiles: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: How-to guides served as ``skill://<id>/<name>/SKILL.md`` resources.
    skills: tuple[Skill, ...] = ()
    #: The extension's own work, for Activity (``services/activity.py``),
    #: so a person and an agent see it beside syncs and exports in one list.
    #: Called with the region's service context, the knowledge base (or
    #: ``None`` for the default) and a limit; returns mappings with ``id``,
    #: ``kind``, ``label`` and ``state`` (one of ``activity.STATES``), and
    #: optionally ``outcome``, ``detail``, ``error``, ``started_at``,
    #: ``finished_at`` and ``link`` (a UI route of the extension's own).
    #: Optional; a failure leaves the extension out of that answer, named in
    #: its ``unavailable``, and never fails the list.
    activity: Callable[[Any, str | None, int], Iterable[Mapping[str, Any]]] | None = None
    #: Work an extension runs beside a serving process, for as long as it
    #: serves: called once with a :class:`BackgroundContext`, it returns an
    #: object with ``start()`` and ``stop()``, or ``None`` to run nothing here.
    #: GTM researches catalog companies here so the writer is not held for it.
    background: Callable[[BackgroundContext], Any] | None = None
    #: Dismiss finished Activity entries without deleting underlying work.
    #: Receives context, knowledge base and an unqualified entry id (or None
    #: for all finished entries visible to the caller). Returns the count.
    clear_activity: Callable[[Any, str | None, str | None], int] | None = None
    #: Entities this extension knows by identity, for the entity registry
    #: (`graph/entity_registry.py`): called with the state store and a
    #: knowledge base, it yields mappings with ``id``, ``label`` and any of
    #: ``names``, ``domains`` and ``emails``. A mention spelled like one joins
    #: its entry. Read on the sync path, so it must be a few indexed reads.
    entity_seeds: Callable[[Any, str], Iterable[Mapping[str, Any]]] | None = None
    #: A page renderer for web sources set to ``sync.fetch: rendered``: called
    #: with no arguments, it returns ``render(url) -> (final_url, content_type,
    #: html)``, or None when this region runs no renderer. It must refuse a
    #: result that left the requested host and run nothing in this process.
    page_renderer: Callable[[], Callable[[str], tuple[str, str, str]] | None] | None = None
    #: Routes that prove their caller themselves (a chat platform's signed
    #: webhook), under ``/<id>/``. The front door asks no bearer token for them,
    #: so their handlers run with no identity bound and must verify the request
    #: and bind one (a linked person) before calling any service.
    public_paths: tuple[str, ...] = ()


@cache
def installed_extensions() -> tuple[Extension, ...]:
    """Load trusted, explicitly installed distributions before serving traffic."""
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
        if any(not re.fullmatch(r"/[a-z][a-z0-9-]*", path) for path in extension.ui_routes):
            raise RuntimeError(f"Invalid UI route declared by extension {extension.id}")
        if any(
            not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", name)
            for command in extension.chat_commands
            for name in (command.name, *command.aliases)
        ):
            raise RuntimeError(f"Invalid chat keyword declared by extension {extension.id}")
        for profile, names in extension.mcp_profiles.items():
            if profile not in MCP_PROFILES:
                raise RuntimeError(f"Unknown MCP profile {profile!r} declared by {extension.id}")
            foreign = sorted(set(names) - set(extension.mcp_permissions))
            if foreign:
                # A profile lists the extension's own tools only: anything
                # else would let one extension reshape core's or another's.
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
    return tuple(found)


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


def page_renderer() -> Callable[[str], tuple[str, str, str]] | None:
    """The first installed extension's page renderer, or None (`sync.fetch: rendered`)."""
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
    """Every extension chat keyword and alias -> (extension id, command)."""
    return {
        name: (extension.id, command)
        for extension in installed_extensions()
        for command in extension.chat_commands
        for name in (command.name, *command.aliases)
    }


@cache
def extension_ui_routes() -> frozenset[str]:
    return frozenset(path for extension in installed_extensions() for path in extension.ui_routes)


@cache
def extension_public_paths() -> frozenset[str]:
    """Extension routes that verify their own caller (``Extension.public_paths``)."""
    return frozenset(
        path for extension in installed_extensions() for path in extension.public_paths
    )


@cache
def extension_provenance_types() -> frozenset[str]:
    return frozenset(
        source.provenance.node_type for source in extension_sources().values() if source.provenance
    )


def source_settings(data: dict, source: SourceContribution) -> dict | None:
    """Read the current settings envelope or an extension's earlier wire format."""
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
