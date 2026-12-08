"""Robots exclusion rules shared by the static fetcher and browser renderer."""

from urllib.parse import urlsplit

AGENT = "PheasantResearch"
ROBOTS_LIMIT = 192_000


def allowed(robots: str, target: str) -> bool:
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
        elif key in {"allow", "disallow"} and agents:
            rules.append((key, value))
    groups.append((agents, rules))
    matching = [r for a, r in groups if AGENT.lower() in a]
    if not matching:
        matching = [r for a, r in groups if "*" in a]
    parts = urlsplit(target)
    path = parts.path + ("?" + parts.query if parts.query else "")
    best = (0, True)
    for group in matching:
        for key, pattern in group:
            if not pattern:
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
