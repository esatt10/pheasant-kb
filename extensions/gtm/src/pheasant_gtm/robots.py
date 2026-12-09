"""Robots exclusion rules shared by the static fetcher and browser renderer."""

from urllib.parse import urlsplit

AGENT = "PheasantResearch"
#: What every request says it is: the product token robots.txt groups match,
#: in the form crawlers conventionally identify themselves. It names no
#: browser and is the same on every request, refused or not.
USER_AGENT = f"Mozilla/5.0 (compatible; {AGENT}/1.0)"
ROBOTS_LIMIT = 192_000
#: The longest Crawl-delay honoured as written; a longer one is read as this.
#: A research run waits at most two minutes for a host (workflow.MAX_STEP_DELAY),
#: so a host asking for more is read at this pace until that budget ends it.
MAX_CRAWL_DELAY = 120.0


def _groups(robots: str) -> list[tuple[list[str], list[tuple[str, str]]]]:
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    for line in robots.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif key in {"allow", "disallow", "crawl-delay"} and agents:
            rules.append((key, value))
    groups.append((agents, rules))
    return groups


def _matching(robots: str) -> list[list[tuple[str, str]]]:
    """The rules of the groups naming this crawler, else of the ``*`` groups."""

    groups = _groups(robots)
    matching = [r for a, r in groups if AGENT.lower() in a]
    return matching or [r for a, r in groups if "*" in a]


def crawl_delay(robots: str) -> float | None:
    """Seconds this crawler is asked to leave between requests, or ``None``.

    ``Crawl-delay`` is not in RFC 9309, but sites that write it mean it; the
    largest value in the matching groups is honoured, up to MAX_CRAWL_DELAY.
    """

    delays = []
    for group in _matching(robots):
        for key, value in group:
            if key != "crawl-delay":
                continue
            try:
                seconds = float(value)
            except ValueError:
                continue
            if seconds == seconds and seconds > 0:  # not NaN
                delays.append(min(seconds, MAX_CRAWL_DELAY))
    return max(delays) if delays else None


def allowed(robots: str, target: str) -> bool:
    matching = _matching(robots)
    parts = urlsplit(target)
    path = parts.path + ("?" + parts.query if parts.query else "")
    best = (0, True)
    for group in matching:
        for key, pattern in group:
            if key == "crawl-delay" or not pattern:
                continue
            end = pattern.endswith("$")
            pieces = pattern.removesuffix("$").split("*")
            # Bound wildcard matching independently of the publisher's file size.
            if len(pieces) > 12 or len(pattern) > 2048:
                if key == "disallow":
                    return False
                continue
            # Match star-separated literals in order. Earliest matches leave the
            # most room for later literals and avoid regex backtracking.
            if not path.startswith(pieces[0]):
                continue
            offset = len(pieces[0])
            middle = pieces[1:-1] if end and len(pieces) > 1 else pieces[1:]
            for piece in middle:
                found = path.find(piece, offset)
                if found < 0:
                    break
                offset = found + len(piece)
            else:
                if not end or (
                    path.endswith(pieces[-1])
                    and (
                        offset <= len(path) - len(pieces[-1])
                        if len(pieces) > 1
                        else offset == len(path)
                    )
                ):
                    best = max(best, (sum(map(len, pieces)), key == "allow"))
    return best[1]
