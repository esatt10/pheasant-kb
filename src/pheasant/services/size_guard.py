from __future__ import annotations

from pheasant.persistence import size_limit
from pheasant.services import ServiceContext
from pheasant.services.errors import KnowledgeBaseFull
from pheasant.services.upkeep_errors import DiskFull, DiskLow
from pheasant.upkeep import pressure


def require_disk(context: ServiceContext) -> None:
    level, disk = pressure.disk_level(context.config)
    if level != pressure.REFUSE or disk is None:
        return
    settings = context.config.upkeep.disk
    wanted = max(
        disk.total * (100.0 - settings.refuse_percent + settings.lift_points) / 100.0,
        settings.refuse_free_gb * 2 * 1024**3,
    )
    raise DiskFull(pressure.sentence(disk), max(0.1, (wanted - disk.free) / 1024**3))


def require_export_room(context: ServiceContext) -> None:
    require_disk(context)
    if (why := pressure.paused(context.config)) is not None:
        raise DiskLow(why)


def require_room(context: ServiceContext, kb_id: str | None = None) -> None:
    require_disk(context)
    if kb_id is None:
        try:
            kb_id = context.knowledge_base()
        except Exception:  # noqa: BLE001 - an unknown one is refused by the operation itself
            kb_id = None
    full = size_limit.reached(context.config, context.state, kb_id)
    if full is not None:
        raise KnowledgeBaseFull(full["indexed_bytes"], full["limit_gb"])
