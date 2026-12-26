from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pheasant.upkeep import pressure

logger = logging.getLogger(__name__)

CHECK_SECONDS = 30.0
ANSWER_SECONDS = 10.0
SLOW_SECONDS = 5.0
STRIKES = 3
START_GRACE_SECONDS = 120.0


class Watchdog:
    def __init__(
        self,
        config: Any,
        state: Any,
        service: str,
        *,
        ask: Callable[[], None] | None = None,
        leave: Callable[[], Any] | None = None,
        notes: Path | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self.service = service
        self.ask = ask or self._ask_health
        self.leave = leave or (lambda: os._exit(70))
        self.notes = notes or Path(tempfile.gettempdir()) / f"pheasant-restarts-{service}.json"
        self.failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> Watchdog:
        self._thread = threading.Thread(target=self._run, name="pheasant-watchdog", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _ask_health(self) -> None:
        url = f"http://127.0.0.1:{int(self.config.server.port)}/health"
        with urllib.request.urlopen(url, timeout=ANSWER_SECONDS) as reply:  # noqa: S310
            reply.read()

    def _run(self) -> None:
        self._stop.wait(START_GRACE_SECONDS)
        self.report()
        while not self._stop.wait(CHECK_SECONDS):
            self.check()

    def check(self) -> None:
        pressure.step(self.config)
        started = time.monotonic()
        try:
            self.ask()
        except Exception as exc:  # noqa: BLE001 - no answer is the finding
            self.failures += 1
            pressure.note_slow_health()
            logger.warning(
                "%s did not answer its own health check (%s of %s): %s",
                self.service,
                self.failures,
                STRIKES,
                exc,
            )
            if self.failures >= STRIKES:
                self._restart()
            return
        self.failures = 0
        if time.monotonic() - started >= SLOW_SECONDS:
            pressure.note_slow_health()

    def _recent(self) -> list[str]:
        try:
            held = json.loads(self.notes.read_text())
        except (OSError, ValueError):
            return []
        since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        return [str(at) for at in held.get("at", []) if str(at) >= since]

    def _restart(self) -> None:
        settings = self.config.upkeep
        if not (settings.enabled and settings.restart_when_stuck):
            return
        recent = self._recent()
        if len(recent) >= int(settings.restarts_per_hour):
            logger.error(
                "%s is frozen and was restarted %s times this hour; it needs a person",
                self.service,
                len(recent),
            )
            return
        now = datetime.now(UTC).isoformat()
        self.notes.write_text(json.dumps({"at": [*recent, now], "untold": now}))
        logger.error("%s is frozen; ending the process so it starts again", self.service)
        self.leave()

    def report(self) -> None:
        from pheasant.persistence import workspace_scope
        from pheasant.upkeep import repairs

        try:
            held = json.loads(self.notes.read_text())
        except (OSError, ValueError):
            return
        if not held.get("untold"):
            return
        try:
            with workspace_scope.pool(), workspace_scope.system():
                repairs.note_restart(
                    self.state,
                    self.service,
                    datetime.fromisoformat(held["untold"]),
                    "it did not answer three health checks in a row",
                )
        except Exception:  # noqa: BLE001 - told at the next start instead
            logger.warning("Could not record the restart of %s", self.service, exc_info=True)
            return
        self.notes.write_text(json.dumps({"at": held.get("at", [])}))


def start(config: Any, state: Any, service: str) -> Watchdog:
    return Watchdog(config, state, service).start()
