from __future__ import annotations

import math


def optimal_checkpoint_interval(
    save_seconds: float,
    *,
    mtbf_seconds: float,
    floor_seconds: float,
    ceiling_seconds: float,
) -> float:
    if save_seconds <= 0 or mtbf_seconds <= 0:
        return floor_seconds
    interval = math.sqrt(2.0 * save_seconds * mtbf_seconds)
    if ceiling_seconds > 0:
        interval = min(interval, ceiling_seconds)
    return max(floor_seconds, interval)
