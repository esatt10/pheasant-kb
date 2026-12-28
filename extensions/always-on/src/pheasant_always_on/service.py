from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from pheasant.security import workers
from pheasant.services import agent_settings, run_engine, schedule_runs
from pheasant_always_on.interests import offers
from pheasant_always_on.work import HANDLERS

logger = logging.getLogger(__name__)

LOOK_SECONDS = 5.0
WORK_SECONDS = 2.0
DUE_SECONDS = 30.0


class AgentService:
    def __init__(self, services: Any) -> None:
        self.services = services
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def look(self) -> bool:
        run_engine.read_changes(self.services, lambda events: offers(self.services, events))
        return False

    def due(self) -> bool:
        schedule_runs.tick(self.services)
        return False

    def start(self) -> AgentService:
        agents = self.services.config.agents
        if agents.enabled:
            self._run("agent-look", self.look, LOOK_SECONDS)
        if agents.schedules_enabled:
            self._run("agent-due", self.due, DUE_SECONDS)
        for number in range(agent_settings.rules(self.services).max_running):
            worker = run_engine.Worker(self.services, HANDLERS)
            self._run(
                f"agent-work-{number}", lambda held=worker: bool(held.run_once()), WORK_SECONDS
            )
        return self

    def _run(self, name: str, step: Callable[[], bool], seconds: float) -> None:
        def loop() -> None:
            while not self._stop.wait(seconds):
                try:
                    while step() and not self._stop.is_set():
                        pass
                except Exception:  # noqa: BLE001 - the next pass tries again
                    logger.warning("%s could not finish a pass", name, exc_info=True)

        thread = threading.Thread(
            target=workers.running_as(workers.AGENT_JOBS, loop), name=name, daemon=True
        )
        thread.start()
        self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=5)
