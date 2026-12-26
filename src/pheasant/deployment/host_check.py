from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pheasant.deployment import memory_plan

GB = 1024**3
Run = Callable[[list[str]], str | None]


def run_command(command: list[str]) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603
            command, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def docker_memory(run: Run = run_command) -> int | None:
    text = (run(["docker", "info", "--format", "{{.MemTotal}}"]) or "").strip()
    return int(text) if text.isdigit() and int(text) else None


def disk_file(environ: Any = None) -> Path | None:
    env = os.environ if environ is None else environ
    base = env.get("LOCALAPPDATA")
    if not base:
        return None
    folder = Path(base) / "Docker" / "wsl"
    for part in ("disk/docker_data.vhdx", "data/ext4.vhdx"):
        if (folder / part).is_file():
            return folder / part
    return None


def _size(text: str) -> int:
    units = {"TB": 1000**4, "GB": 1000**3, "MB": 1000**2, "kB": 1000, "B": 1}
    number = str(text or "").split(" ")[0]
    for unit, factor in units.items():
        if number.endswith(unit):
            try:
                return int(float(number[: -len(unit)]) * factor)
            except ValueError:
                return 0
    return 0


def inspect(run: Run = run_command, environ: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"docker": False, "findings": [], "commands": []}
    memory = docker_memory(run)
    if memory is None:
        out["findings"].append("Docker did not answer, so its memory and disk were not checked.")
        return out
    out.update(docker=True, memory_bytes=memory)
    used = 0
    for line in (run(["docker", "system", "df", "--format", "{{json .}}"]) or "").splitlines():
        entry = json.loads(line)
        used += _size(entry.get("Size", ""))
        out.setdefault("usage", {})[entry.get("Type", "")] = {
            "bytes": _size(entry.get("Size", "")),
            "reclaimable_bytes": _size(entry.get("Reclaimable", "")),
        }
    left = (run(["docker", "images", "-q", "--filter", "dangling=true"]) or "").split()
    out["leftover_images"] = len(set(left))
    if left:
        out["findings"].append(f"{len(set(left))} leftover image(s) no container uses.")
        out["commands"].append("docker image prune")
    held = disk_file(environ)
    if held is not None:
        size = held.stat().st_size
        out["disk_file"] = {"path": str(held), "bytes": size, "used_bytes": used}
        drive = shutil.disk_usage(held)
        out["drive"] = {"free_bytes": drive.free, "total_bytes": drive.total}
        if used and size > used * 1.5 and size - used > 10 * GB:
            out["findings"].append(
                f"Docker's disk file is {size / GB:.0f} GB and holds {used / GB:.0f} GB. "
                "It does not shrink by itself."
            )
            out["commands"] += [
                "wsl --shutdown",
                f'Optimize-VHD -Path "{held}" -Mode Full',
            ]
    return out


def lines(found: dict[str, Any]) -> list[str]:
    out = []
    if found.get("memory_bytes"):
        out.append(f"Docker memory: {found['memory_bytes'] / GB:.1f} GB")
        try:
            chosen = memory_plan.plan(found["memory_bytes"])
        except memory_plan.MachineTooSmall as exc:
            out.append(f"WARNING: {exc}")
        else:
            total = memory_plan.total_of(chosen)
            out.append(f"Limits that fit: {total / GB:.1f} GB (pheasant compose-env writes them)")
    if held := found.get("disk_file"):
        out.append(
            f"Docker disk file: {held['bytes'] / GB:.1f} GB, "
            f"holding {held['used_bytes'] / GB:.1f} GB"
        )
        out.append(f"Free on that drive: {found['drive']['free_bytes'] / GB:.1f} GB")
    out += [f"NOTE: {finding}" for finding in found["findings"]]
    if found["commands"]:
        out.append("Commands that win space back (nothing was run):")
        out += [f"  {command}" for command in found["commands"]]
    return out
