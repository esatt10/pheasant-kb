from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

MB = 1024 * 1024
SHARE = 0.9
SERVICES = (
    ("POSTGRES", 2048, 1280, 4096),
    ("NATS", 192, 128, 256),
    ("API", 2048, 1024, 4096),
    ("GRAPH", 1024, 512, 2560),
    ("INDEXER", 2560, 1024, 6144),
    ("LOGGER", 256, 256, 1024),
)
WORKER = (384, 512)
LIMITS_ENV = "PHEASANT_MEMORY_LIMITS"
_UNITS = {"": 1, "b": 1, "k": 1024, "m": MB, "g": 1024 * MB}


class MachineTooSmall(ValueError):
    pass


def smallest() -> int:
    return (sum(low for _name, _mid, low, _high in SERVICES) + WORKER[0]) * MB


def plan(total: int) -> dict[str, int]:
    room = int(total * SHARE) // MB
    floor = smallest() // MB
    if room < floor:
        raise MachineTooSmall(
            f"Docker has {total / 1024**3:.1f} GB. Pheasant needs at least "
            f"{floor / SHARE / 1024:.1f} GB to run every service."
        )
    scale = room / (sum(mid for _name, mid, _low, _high in SERVICES) + 2 * WORKER[0])
    out = {
        name: max(low, min(high, int(mid * scale) // 64 * 64)) for name, mid, low, high in SERVICES
    }
    left = room - sum(out.values())
    while left < WORKER[0]:
        name = max(
            (service for service in SERVICES if out[service[0]] > service[2]),
            key=lambda service: out[service[0]] - service[2],
        )[0]
        out[name] -= 64
        left += 64
    size = WORKER[1] if left >= 4 * WORKER[1] else WORKER[0]
    return {**out, "WORKER": size, "WORKERS": max(1, min(4, left // size))}


def variables(chosen: Mapping[str, int]) -> dict[str, str]:
    out = {
        f"PHEASANT_{name}_MEMORY": f"{size}m" for name, size in chosen.items() if name != "WORKERS"
    }
    return {**out, "PHEASANT_WORKERS": str(chosen["WORKERS"])}


def total_of(chosen: Mapping[str, int]) -> int:
    fixed = sum(size for name, size in chosen.items() if name not in ("WORKER", "WORKERS"))
    return (fixed + chosen["WORKER"] * chosen["WORKERS"]) * MB


def _bytes(text: str) -> int:
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([bkmg]?)b?\s*", text.lower())
    return int(float(found.group(1)) * _UNITS[found.group(2)]) if found else 0


def configured(env: Mapping[str, str] | None = None) -> dict[str, int]:
    text = (env if env is not None else os.environ).get(LIMITS_ENV, "")
    out: dict[str, int] = {}
    for part in text.split(","):
        name, _, value = part.partition("=")
        times, _, size = value.rpartition("*")
        if name.strip() and size:
            count = int(times) if times.strip().isdigit() else 1
            out[name.strip()] = _bytes(size) * count
    return out


def comparison(total: int | None, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    limits = configured(env)
    if not limits or not total:
        return None
    allowed = sum(limits.values())
    out: dict[str, Any] = {
        "limits_bytes": allowed,
        "machine_bytes": total,
        "percent": round(100.0 * allowed / total, 1),
        "services": limits,
        "too_high": allowed > total * SHARE,
        "settings": None,
    }
    if out["too_high"]:
        try:
            out["settings"] = variables(plan(total))
        except MachineTooSmall as exc:
            out["too_small"] = str(exc)
    return out
