from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["InvalidWorkspace", "UnknownWorkspace", "WorkspaceConflict", "WorkspaceNoCapacity"]


class UnknownWorkspace(ServiceError):
    status = 404
    code = "UNKNOWN_WORKSPACE"


class WorkspaceConflict(ServiceError):
    status = 409
    code = "WORKSPACE_CONFLICT"


class InvalidWorkspace(ServiceError):
    status = 400
    code = "INVALID_WORKSPACE"


class WorkspaceNoCapacity(ServiceError):
    status = 409
    code = "WORKSPACE_NO_CAPACITY"
