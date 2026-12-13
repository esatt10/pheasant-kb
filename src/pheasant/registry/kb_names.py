"""Whose a source is, read off its name: ``<kb>~<name>`` belongs to ``<kb>``.

A region holds one *configured* knowledge base (``pheasant.name``) and any
number of *pooled* ones created while it runs (``services/knowledge_bases.py``),
all sharing the same database, queue, indexer and graph. Source ids are
global (an artifact id is ``file:{source}:{path}:...``), so a pooled
knowledge base's sources are qualified with its id and a separator no slug
can contain. Two consequences are deliberate:

* Ownership is a property of the name, so every path that registers a source
  (quick add, ``register_source``, an upload, an install, an adoption) files it
  under the right knowledge base without being told, and no stable id grammar
  changes: an unqualified name is the configured knowledge base's, exactly as
  every source registered before this existed (``docs/graph_model.md``).
* Two knowledge bases may each have a source called ``docs``: they are
  ``team-a~docs`` and ``team-b~docs``, and neither can name the other's.
"""

from __future__ import annotations

import re
from typing import Any

#: Not a slug character, not a path separator, legal in a URL path segment.
SEP = "~"

#: A pooled knowledge base's id: what goes in ``/k/<id>/`` and before ``~``.
KB_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$")


def qualify(kb_id: str, name: str, configured: str) -> str:
    """``name`` as ``kb_id`` registers it. The configured knowledge base's are bare."""

    if kb_id == configured or not name:
        return name
    if owner_of(name, configured) == kb_id:
        return name
    return f"{kb_id}{SEP}{name}"


def owner_of(name: str, configured: str) -> str:
    """The knowledge base a source name belongs to."""

    prefix, sep, rest = str(name or "").partition(SEP)
    if sep and rest and KB_ID.match(prefix):
        return prefix
    return configured


def local_name(name: str) -> str:
    """The name without its knowledge base, as a person in that knowledge base reads it."""

    prefix, sep, rest = str(name or "").partition(SEP)
    return rest if sep and rest and KB_ID.match(prefix) else str(name or "")


#: Lookups ``services/kb_scope.py`` keeps for a couple of seconds (which
#: sources a knowledge base owns). Kept here, below the services layer, so the
#: source registry can drop them the moment it registers a source.
CACHE: dict[tuple[int, str], tuple[float, object]] = {}


def invalidate() -> None:
    CACHE.clear()


def owned_source_names(state: Any, kb_id: str, configured: str) -> list[str]:
    """Names of the sources ``kb_id`` owns, removed ones excluded (uncached)."""

    rows = state.rows(
        "SELECT s.name FROM sources s WHERE s.knowledge_base_id=? "
        "AND NOT EXISTS (SELECT 1 FROM removed_sources r WHERE r.source_id=s.id) "
        "ORDER BY s.name",
        (kb_id,),
    )
    return [str(row["name"]) for row in rows if owner_of(str(row["name"]), configured) == kb_id]


def pooled_source_names(state: Any, configured: str) -> list[str]:
    """Every source a pooled knowledge base owns: what the configured one leaves out (uncached).

    Keyed off the lifecycle table, not "any other id": a region whose
    ``pheasant.name`` was renamed keeps its old sources under the old id, and
    those are still the configured knowledge base's.
    """

    rows = state.rows(
        "SELECT s.name FROM sources s JOIN knowledge_base_lifecycle l "
        "ON l.kb_id=s.knowledge_base_id WHERE s.knowledge_base_id<>? ORDER BY s.name",
        (configured,),
    )
    return [str(row["name"]) for row in rows]
