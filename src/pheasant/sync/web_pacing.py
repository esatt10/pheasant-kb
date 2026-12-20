from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from pheasant import cancel_scope

logger = logging.getLogger(__name__)

PACED_RUN_SECONDS = 3300.0

ROBOTS_AGENT = "pheasant"

ROBOTS_TTL_SECONDS = 86400.0


def crawl_delay(robots_txt: str, agent: str = ROBOTS_AGENT) -> float:
    groups: list[tuple[set[str], float | None]] = []
    agents: set[str] = set()
    delay: float | None = None
    in_rules = False
    for raw in robots_txt.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                groups.append((agents, delay))
                agents, delay, in_rules = set(), None, False
            agents.add(value.lower())
        elif agents:
            in_rules = True
            if key == "crawl-delay":
                try:
                    delay = max(0.0, float(value))
                except ValueError:
                    pass
    if agents:
        groups.append((agents, delay))
    for wanted in (agent.lower(), "*"):
        for names, value in groups:
            if wanted in names and value is not None:
                return value
    return 0.0


class HostPacer:
    def __init__(
        self,
        source: Any,
        fetch_robots: Callable[[str], str | None],
        *,
        known: dict[str, Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        wall: Callable[[], float] = time.time,
    ) -> None:
        sync = source.sync
        self.override = getattr(sync, "min_request_interval_seconds", None)
        self.respect_robots = bool(getattr(sync, "respect_robots", True))
        self.max_items = getattr(sync, "max_items_per_run", None)
        self._fetch_robots = fetch_robots
        self._clock = clock
        self._sleep = sleep if sleep is not None else cancel_scope.sleep
        self._lock = threading.Lock()
        self._delays: dict[str, float] = {}
        self._next: dict[str, float] = {}
        self._requests: dict[str, int] = {}
        self.deferred = 0
        self._wall = wall
        self._robots: dict[str, dict[str, float]] = {
            str(host): dict(entry)
            for host, entry in (known or {}).items()
            if isinstance(entry, dict)
        }

    def delay_for(self, url: str) -> float:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        with self._lock:
            if host in self._delays:
                return self._delays[host]
        if self.override is not None:
            delay = max(0.0, float(self.override))
        elif self.respect_robots and self._fresh(host):
            delay = float(self._robots[host].get("delay") or 0.0)
        elif self.respect_robots and parsed.scheme in ("http", "https"):
            try:
                text = self._fetch_robots(f"{parsed.scheme}://{parsed.netloc}/robots.txt")
            except Exception as exc:  # noqa: BLE001 - no robots.txt is no delay
                logger.debug("robots.txt for %s unreadable: %s", host, exc)
                text = None
            delay = crawl_delay(text or "")
            with self._lock:
                self._robots[host] = {"delay": delay, "checked_at": self._wall()}
            if delay:
                logger.info("%s asks for %.0f s between requests (robots.txt)", host, delay)
        else:
            delay = 0.0
        with self._lock:
            return self._delays.setdefault(host, delay)

    def _fresh(self, host: str) -> bool:
        entry = self._robots.get(host)
        checked = entry.get("checked_at") if entry else None
        return isinstance(checked, int | float) and self._wall() - checked < ROBOTS_TTL_SECONDS

    def robots_state(self) -> dict[str, dict[str, float]]:
        with self._lock:
            return {host: dict(entry) for host, entry in self._robots.items()}

    def budget(self, delay: float) -> int | None:
        if self.max_items is not None:
            return max(0, int(self.max_items))
        if delay > 0:
            return max(1, int(PACED_RUN_SECONDS // delay))
        return None

    def plan(self, urls: list[str]) -> set[str]:
        over: set[str] = set()
        planned: dict[str, int] = {}
        for url in urls:
            host = urlparse(url).netloc.lower()
            limit = self.budget(self.delay_for(url))
            if limit is not None and planned.get(host, 0) >= limit:
                over.add(url)
            else:
                planned[host] = planned.get(host, 0) + 1
        with self._lock:
            self.deferred = len(over)
        return over

    def admit(self, url: str) -> None:
        delay = self.delay_for(url)
        host = urlparse(url).netloc.lower()
        with self._lock:
            self._requests[host] = self._requests.get(host, 0) + 1
            now = self._clock()
            slot = max(now, self._next.get(host, 0.0))
            self._next[host] = slot + delay
        wait = slot - self._clock()
        if wait > 0:
            self._sleep(wait)

    def report(self) -> dict[str, Any]:
        with self._lock:
            return {
                "crawl_delays": {h: d for h, d in self._delays.items() if d > 0},
                "requests": dict(self._requests),
                "budget_deferred": self.deferred,
            }
