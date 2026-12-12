"""What every harness operation needs, assembled once from the host's context."""

from __future__ import annotations

import threading
from typing import Any

from pheasant_harness import journal_push
from pheasant_harness.blobs import BlobStore
from pheasant_harness.broker import Broker
from pheasant_harness.connections import Gateway
from pheasant_harness.registry import Registry
from pheasant_harness.sandbox import SandboxManager
from pheasant_harness.store import RunStore


class Harness:
    def __init__(self, services: Any, *, sandbox_root: str | None = None):
        self.services = services
        self.config = services.config
        self.state = services.state
        self.kb_id = services.config.knowledge_base_id
        self.blobs = BlobStore(self.state)
        self.registry = Registry(self)
        self.sandboxes = SandboxManager(self, sandbox_root)
        self.broker = Broker(self)
        self.connections = Gateway(self)
        self.runs = RunStore(self.state, self.kb_id)
        # Join the fleet's journal subject off the request path: a broker that
        # is slow to answer must not hold the first request that built this.
        threading.Thread(
            target=journal_push.attach,
            args=(self.config, self.kb_id),
            name="pheasant-harness-journal",
            daemon=True,
        ).start()


_CACHE: dict[tuple[int, str], Harness] = {}


def harness_for(services: Any) -> Harness:
    """One harness per state store and knowledge base.

    Keyed by the store rather than the context object: a request may carry a
    copy of the context (``services.models.effective`` lays an Admin's model
    defaults over the config), and a harness per copy would be a runner thread
    per question.
    """
    key = (id(services.state), str(services.config.knowledge_base_id))
    found = _CACHE.get(key)
    if found is None or found.state is not services.state:
        found = _CACHE[key] = Harness(services)
    return found
