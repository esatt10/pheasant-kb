from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI

logger = logging.getLogger(__name__)


def register_fluid_pilot(app: FastAPI, *, services: Any) -> None:
    from pheasant.api.fluid_ask_routes import register_fluid_ask_routes
    from pheasant.api.fluid_canvas_routes import register_fluid_canvas_routes
    from pheasant.api.fluid_entity_routes import register_fluid_entity_routes
    from pheasant.api.fluid_evidence_history_routes import register_fluid_evidence_history_routes
    from pheasant.api.fluid_evidence_routes import register_fluid_evidence_routes
    from pheasant.api.fluid_routes import register_fluid_routes
    from pheasant.api.fluid_search_routes import register_fluid_search_routes
    from pheasant.services.fluid_cut import pilot_enabled

    if not pilot_enabled():
        return
    register_fluid_search_routes(app, services=services)
    register_fluid_ask_routes(app, services=services)
    register_fluid_canvas_routes(app, services=services)
    register_fluid_entity_routes(app, services=services)
    register_fluid_evidence_history_routes(app, services=services)
    register_fluid_evidence_routes(app, services=services)
    register_fluid_routes(app, services=services)


def start_fluid_upkeep(app: FastAPI, *, services: Any) -> None:
    from pheasant.persistence import fluid_schema
    from pheasant.services import fluid_evidence
    from pheasant.services.fluid_cut import pilot_enabled

    if not pilot_enabled():
        return

    def purge() -> None:
        try:
            fluid_evidence.purge_expired(services.state)
        except Exception:
            logger.warning("Expired Knowledge Builder evidence was not removed", exc_info=True)

    if fluid_schema.prepare(services.state):
        purge()
    app.state.scheduler_upkeep.append(purge)
