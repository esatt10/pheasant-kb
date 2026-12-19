"""Background service coordinating enrichment with committed document storage."""

from __future__ import annotations

import logging
import threading
from typing import Any

from pheasant.persistence.question_companions import process_job, reconcile

logger = logging.getLogger(__name__)


class CompanionService:
    def __init__(self, state: Any):
        self.state = state
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="question-companions", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                from pheasant.services.companion_enrichment import configured_enrich

                job = process_job(self.state, enrich=configured_enrich)
                count = reconcile(self.state, enrich=configured_enrich)
                count += int(job)
            except Exception:  # noqa: BLE001 - retry after transient database failure
                logger.warning("Question companion reconciliation failed", exc_info=True)
                count = 0
            self._stop.wait(2 if count else 10)
