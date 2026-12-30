from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

NEAR_MS = 1500
SETTLED_MS = 60_000
SHORTEST_MS = 8_000
LONGEST_MS = 120_000


@dataclass(frozen=True)
class Moment:
    start_ms: int
    end_ms: int


def _nearest(values: Sequence[int], at: int, within: int) -> int | None:
    place = bisect_left(values, at)
    near = [v for v in values[max(0, place - 1) : place + 1] if abs(v - at) <= within]
    return min(near, key=lambda v: abs(v - at)) if near else None


def _next_cut(
    start: int, end: int, changes: Sequence[int], pauses: Sequence[int], quiet: bool
) -> int:
    latest = min(end, start + LONGEST_MS)
    for change in changes[bisect_right(changes, start + SHORTEST_MS) :]:
        if change > min(latest, start + SETTLED_MS):
            break
        pause = change if quiet else _nearest(pauses, change, NEAR_MS)
        if pause is not None and start + SHORTEST_MS <= pause < latest:
            return pause
    settled = bisect_left(pauses, start + SETTLED_MS)
    if settled < len(pauses) and pauses[settled] <= latest:
        return pauses[settled]
    if quiet:
        later = bisect_left(changes, start + SETTLED_MS)
        if later < len(changes) and changes[later] <= latest:
            return changes[later]
    return latest


def cut(
    duration_ms: int,
    changes: Sequence[int] = (),
    pauses: Sequence[int] = (),
    edges: Sequence[int] = (),
    *,
    quiet: bool = False,
) -> list[Moment]:
    if duration_ms <= 0:
        return []
    changes = sorted({c for c in changes if 0 < c < duration_ms})
    pauses = sorted({p for p in pauses if 0 < p < duration_ms})
    forced = sorted({e for e in edges if 0 < e < duration_ms})
    moments: list[Moment] = []
    start = 0
    for wall in [*forced, duration_ms]:
        while start < wall:
            at = _next_cut(start, wall, changes, pauses, quiet)
            if 0 < wall - at < SHORTEST_MS and wall - start <= LONGEST_MS:
                at = wall
            moments.append(Moment(start, at))
            start = at
    return moments


def still_times(moment: Moment, changes: Sequence[int], most: int = 2) -> list[int]:
    length = moment.end_ms - moment.start_ms
    inside = [c for c in changes if moment.start_ms + 2000 <= c <= moment.end_ms - 1500]
    first = moment.start_ms + min(1000, length // 2)
    if most < 2 or length < 5_000:
        return [first]
    if inside:
        return [first, inside[len(inside) // 2] + 700]
    if length < 12_000:
        return [first]
    if length < 40_000:
        return [moment.start_ms + length // 2]
    return [first, moment.start_ms + length * 2 // 3]


def pieces(duration_ms: int, pauses: Sequence[tuple[int, int]], longest_ms: int) -> list[Moment]:
    middles = sorted((a + b) // 2 for a, b in pauses)
    out, start = [], 0
    while duration_ms - start > longest_ms:
        latest = start + longest_ms
        place = bisect_right(middles, latest) - 1
        at = middles[place] if place >= 0 and middles[place] > start + longest_ms // 2 else latest
        out.append(Moment(start, at))
        start = at
    out.append(Moment(start, duration_ms))
    return out
