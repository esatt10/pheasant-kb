from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["AgentsNotReady"]


class AgentsNotReady(ServiceError):
    status = 409
    code = "AGENTS_NOT_READY"
