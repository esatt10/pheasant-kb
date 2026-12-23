from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import cache_key
from pheasant.services.errors import InvalidRequest

PER_MINUTE = 60
SHARE = 0.10
FLOOR = 200
DAYS = 30
WARN_AT = 0.8
SIZE_SECONDS = 300.0
_SIZES: dict[tuple[int, str, tuple[str, ...]], tuple[float, int]] = {}


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def now() -> str:
    return stamp(datetime.now(UTC))


def parse(per_minute: Any = None, share: Any = None) -> dict[str, Any]:
    try:
        minute = PER_MINUTE if per_minute is None else int(per_minute)
        part = SHARE if share is None else float(share)
    except (TypeError, ValueError):
        raise InvalidRequest("limits are numbers: per_minute and share") from None
    if not 1 <= minute <= 600:
        raise InvalidRequest("per_minute is from 1 to 600 questions")
    if not 0.01 <= part <= 1.0:
        raise InvalidRequest("share is from 0.01 to 1.0 of the passages in 30 days")
    return {"per_minute": minute, "share": round(part, 4), "days": DAYS, "floor": FLOOR}


def wider(before: dict[str, Any], after: dict[str, Any]) -> bool:
    return after["per_minute"] > before["per_minute"] or after["share"] > before["share"]


def count_question(state: Any, company: str, parts: list[str], per_minute: int) -> str | None:
    moment = datetime.now(UTC)
    minute = moment.strftime("%Y-%m-%dT%H:%M")
    over = False
    for part in sorted(parts):
        rows = state.execute_returning(
            "INSERT INTO served_minutes(company, part_kb, minute, asked) VALUES(?,?,?,1) "
            "ON CONFLICT(company, part_kb, minute) DO UPDATE SET asked=served_minutes.asked+1 "
            "RETURNING asked",
            (company, part, minute),
        )
        over = over or int(rows[0]["asked"]) > per_minute
    if not over:
        return None
    return stamp((moment + timedelta(minutes=1)).replace(second=0, microsecond=0))


def part_size(state: Any, part: str, sources: list[str]) -> int:
    key = (cache_key.of(state), part, tuple(sorted(sources)))
    held = _SIZES.get(key)
    if held is not None and held[0] > time.monotonic():
        return held[1]
    clause, params = state.dialect.in_clause("source_id", sorted(sources))
    rows = state.rows(f"SELECT COUNT(*) AS n FROM chunks WHERE {clause}", tuple(params))
    size = int(rows[0]["n"]) if rows else 0
    if len(_SIZES) > 512:
        _SIZES.clear()
    _SIZES[key] = (time.monotonic() + SIZE_SECONDS, size)
    return size


def ceiling(size: int, limits: dict[str, Any]) -> int:
    return max(FLOOR, int(size * float(limits["share"])))


def release(
    state: Any, company: str, part: str, passages: list[str], allowance: int
) -> tuple[set[str], str | None, bool]:
    if not passages:
        return set(), None, False
    moment = datetime.now(UTC)
    since = stamp(moment - timedelta(days=DAYS))
    wanted = list(dict.fromkeys(passages))
    with state.conn as conn:
        conn.execute("SELECT pg_advisory_xact_lock(721119870, hashtext(?))", (f"{company} {part}",))
        conn.execute(
            "DELETE FROM served_releases WHERE company=? AND part_kb=? AND released_at < ?",
            (company, part, since),
        )
        clause, params = state.dialect.in_clause("passage", wanted)
        known = {
            str(row["passage"])
            for row in conn.execute(
                f"SELECT passage FROM served_releases WHERE company=? AND part_kb=? AND {clause}",
                (company, part, *params),
            ).fetchall()
        }
        used = conn.execute(
            "SELECT COUNT(*) AS n, MIN(released_at) AS first FROM served_releases "
            "WHERE company=? AND part_kb=?",
            (company, part),
        ).fetchone()
        room = max(0, allowance - int(used["n"]))
        fresh = [p for p in wanted if p not in known]
        taken = fresh[:room]
        if taken:
            conn.executemany(
                "INSERT INTO served_releases(company, part_kb, passage, released_at) "
                "VALUES(?,?,?,?)",
                [(company, part, p, stamp(moment)) for p in taken],
            )
        near = int(used["n"]) + len(taken) >= WARN_AT * allowance
        tell = False
        if near:
            told = conn.execute(
                "INSERT INTO served_warnings(company, part_kb, told_at) VALUES(?,?,?) "
                "ON CONFLICT(company, part_kb) DO UPDATE SET told_at=excluded.told_at "
                "WHERE served_warnings.told_at < ? RETURNING told_at",
                (company, part, stamp(moment), since),
            ).fetchall()
            tell = bool(told)
    resets = None
    if len(taken) < len(fresh):
        first = str(used["first"] or stamp(moment))
        resets = stamp(datetime.fromisoformat(first.replace("Z", "+00:00")) + timedelta(days=DAYS))
    return known | set(taken), resets, tell


def usage(state: Any, company: str | None, part: str) -> dict[str, Any]:
    if not company:
        return {"passages": 0, "resets_at": None, "warned_at": None}
    since = stamp(datetime.now(UTC) - timedelta(days=DAYS))
    row = state.rows(
        "SELECT COUNT(*) AS n, MIN(released_at) AS first FROM served_releases "
        "WHERE company=? AND part_kb=? AND released_at >= ?",
        (company, part, since),
    )[0]
    told = state.rows(
        "SELECT told_at FROM served_warnings WHERE company=? AND part_kb=? AND told_at >= ?",
        (company, part, since),
    )
    first = str(row["first"] or "")
    return {
        "passages": int(row["n"]),
        "resets_at": stamp(
            datetime.fromisoformat(first.replace("Z", "+00:00")) + timedelta(days=DAYS)
        )
        if first
        else None,
        "warned_at": str(told[0]["told_at"]) if told else None,
    }


def prune(state: Any) -> None:
    moment = datetime.now(UTC)
    state.execute(
        "DELETE FROM served_minutes WHERE minute < ?",
        ((moment - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),),
    )
    since = stamp(moment - timedelta(days=DAYS))
    state.execute("DELETE FROM served_releases WHERE released_at < ?", (since,))
