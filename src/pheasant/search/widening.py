from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

CEILING = 4_000
ROUNDS = 3
MARGIN = 2.0
FULL_ENOUGH = 0.5

Hits = list[dict[str, Any]]
Fetch = Callable[[int], tuple[int, Hits]]


def next_reach(reach: int, survivors: int, wanted: int) -> int:
    guess = int(MARGIN * wanted * reach / survivors) if survivors else reach * 12
    return min(CEILING, max(reach * 3, guess))


def until_enough(
    fetch: Fetch,
    keep: Callable[[Hits], Hits],
    *,
    first: Hits,
    came: int,
    reach: int,
    wanted: int,
) -> Hits:
    from pheasant.request_budget import DeadlineExceeded, check_active

    held = first
    for _ in range(ROUNDS):
        if len(held) >= wanted or came < reach * FULL_ENOUGH or reach >= CEILING:
            break
        reach = next_reach(reach, len(held), wanted)
        try:
            check_active()
            arrived, found = fetch(reach)
        except DeadlineExceeded:
            raise
        except Exception:  # noqa: BLE001 - the narrower page still answers
            logger.warning("search: a wider fetch failed; keeping the first page", exc_info=True)
            break
        grew = arrived > came
        came, held = arrived, keep(found)
        if not grew:
            break
    return held
