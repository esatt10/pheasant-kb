"""Pooled knowledge bases: many knowledge bases on one region's processes.

A region serves its configured knowledge base (``pheasant.name``) and, with
this on, any number of *pooled* ones created while it runs
(``services/knowledge_bases.py``). A pooled knowledge base is a row, not a
deployment: it shares the region's api, indexer, workers, database, queue and
vectors, and what separates it from the others is scope (``services/kb_scope.py``).

This is not ``fleet``, which hands a knowledge base a whole provisioned stack
of its own. Both can be on; with both, ``create_knowledge_base`` places a new
one in the pool unless the caller asks for a slot.
"""

from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class KnowledgeBaseSettings(ModelMixin):
    #: Whether people may create pooled knowledge bases. Off keeps every
    #: existing one readable and refuses new ones.
    enabled: bool = True
    #: Days a new knowledge base lives when its creator names no lifetime.
    #: ``0`` means it lives until someone archives it.
    default_ttl_days: int = 0
    #: How long a removal waits before the knowledge base's sources go, so a
    #: mistaken delete can be cancelled.
    purge_grace_hours: int = 48
    #: Pooled knowledge bases a region holds at once (archived ones count;
    #: purged ones do not).
    max_pooled: int = 200
    #: Indexed content one pooled knowledge base may hold, in GB (``0``: no
    #: limit of its own). Measured like ``storage.knowledge_base_limit_gb``, the
    #: sum of its documents' sizes, and held at the same doors: a sync that
    #: would add content is skipped, and an upload or quick add is refused. The
    #: region's own limit still applies to everything together.
    pooled_limit_gb: float = 0.0
