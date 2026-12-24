from __future__ import annotations

import os
import time

from pheasant.telemetry.sync_trace import beat

SYNC_YIELD_S = max(0.0, float(os.environ.get("PHEASANT_SYNC_YIELD_MS", "1") or 0)) / 1000.0


def serve_yield() -> None:
    beat()
    if SYNC_YIELD_S:
        time.sleep(SYNC_YIELD_S)
