from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OK = "ok"
TIDY = "tidy"
PAUSE = "pause"
REFUSE = "refuse"
LEVELS = (OK, TIDY, PAUSE, REFUSE)

DISK_TTL = 5.0
MEMORY_TTL = 2.0
SLOW_HEALTH_SECONDS = 60.0
FROM_DISK_SECONDS = 600.0
CGROUP = Path("/sys/fs/cgroup")
EASE = (
    "",
    "working on fewer sources at a time",
    "reading files in smaller batches",
    "searching meaning from disk",
    "starting a fresh indexer between sources",
)


@dataclass(frozen=True)
class Disk:
    kind: str
    label: str
    total: int
    free: int

    @property
    def percent(self) -> float:
        return 100.0 * (self.total - self.free) / self.total if self.total else 0.0


@dataclass(frozen=True)
class Memory:
    limit: int | None
    used: int | None
    stalled: float
    blocked: float

    @property
    def percent(self) -> float | None:
        if not self.limit or self.used is None:
            return None
        return 100.0 * self.used / self.limit


_lock = threading.Lock()
_config_path: Path | None = None
_levels: dict[str, str] = {}
_disks: tuple[float, list[Disk]] | None = None
_memory: tuple[float, Memory] | None = None
_slow_until = 0.0
_last_step = 0
_from_disk_until = 0.0


def configure(config_path: str | Path | None) -> None:
    global _config_path, _disks
    with _lock:
        _config_path = Path(config_path) if config_path else None
        _disks = None


def reset() -> None:
    global _disks, _memory, _slow_until, _last_step, _from_disk_until
    with _lock:
        _levels.clear()
        _disks = _memory = None
        _slow_until = _from_disk_until = 0.0
        _last_step = 0
        _database.update(down=False, since=0.0, recovered=0.0)


def _usage(path: Path) -> tuple[int, int, int] | None:
    try:
        found = shutil.disk_usage(path)
        return os.stat(path).st_dev, int(found.total), int(found.free)
    except OSError:
        return None


def disks(config: Any, *, fresh: bool = False) -> list[Disk]:
    global _disks
    now = time.monotonic()
    with _lock:
        if not fresh and _disks is not None and now - _disks[0] < DISK_TTL:
            return list(_disks[1])
        config_path = _config_path
    seen: set[int] = set()
    found: list[Disk] = []
    places = [
        ("data", "Pheasant's disk", Path(config.pheasant.state_path)),
        ("workspace", "The workspace disk", Path(config.pheasant.workspace_root)),
        ("exports", "The exports disk", Path(config.pheasant.exports_path)),
    ]
    if config_path is not None:
        places.append(("computer", "This computer's disk", config_path))
    for kind, label, path in places:
        usage = _usage(path)
        if usage is None or usage[0] in seen or not usage[1]:
            continue
        seen.add(usage[0])
        found.append(Disk(kind, label, usage[1], usage[2]))
    with _lock:
        _disks = (now, found)
    return list(found)


def _raw(disk: Disk, settings: Any, points: float = 0.0) -> str:
    free_gb = disk.free / 1024**3
    if disk.percent >= settings.refuse_percent - points or (
        free_gb < settings.refuse_free_gb * (2.0 if points else 1.0)
    ):
        return REFUSE
    if disk.percent >= settings.pause_percent - points:
        return PAUSE
    if disk.percent >= settings.tidy_percent - points:
        return TIDY
    return OK


def level_of(disk: Disk, settings: Any) -> str:
    risen = LEVELS.index(_raw(disk, settings))
    with _lock:
        before = LEVELS.index(_levels.get(disk.kind, OK))
        if risen >= before:
            now = risen
        else:
            now = max(
                risen, min(before, LEVELS.index(_raw(disk, settings, float(settings.lift_points))))
            )
        _levels[disk.kind] = LEVELS[now]
    return LEVELS[now]


def disk_level(config: Any, *, fresh: bool = False) -> tuple[str, Disk | None]:
    settings = config.upkeep
    if not settings.enabled:
        return OK, None
    worst: tuple[str, Disk | None] = (OK, None)
    for disk in disks(config, fresh=fresh):
        level = level_of(disk, settings.disk)
        if worst[1] is None or LEVELS.index(level) > LEVELS.index(worst[0]):
            worst = (level, disk)
    return worst


def sentence(disk: Disk) -> str:
    return f"{disk.label} is {disk.percent:.0f}% full, with {disk.free / 1024**3:.1f} GB left"


def paused(config: Any) -> str | None:
    level, disk = disk_level(config)
    if disk is None or level not in (PAUSE, REFUSE):
        return None
    return sentence(disk)


def refused(config: Any) -> str | None:
    level, disk = disk_level(config)
    if disk is None or level != REFUSE:
        return None
    return sentence(disk)


def _number(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _stat(name: str) -> int:
    try:
        for line in (CGROUP / "memory.stat").read_text().splitlines():
            key, _, value = line.partition(" ")
            if key == name:
                return int(value)
    except (OSError, ValueError):
        pass
    return 0


def _stalls() -> tuple[float, float]:
    some = full = 0.0
    try:
        for line in (CGROUP / "memory.pressure").read_text().splitlines():
            kind, _, rest = line.partition(" ")
            value = float(dict(part.split("=") for part in rest.split())["avg10"])
            if kind == "some":
                some = value
            elif kind == "full":
                full = value
    except (OSError, ValueError, KeyError):
        pass
    return some, full


def memory(*, fresh: bool = False) -> Memory:
    global _memory
    now = time.monotonic()
    with _lock:
        if not fresh and _memory is not None and now - _memory[0] < MEMORY_TTL:
            return _memory[1]
    current = _number(CGROUP / "memory.current")
    used = None if current is None else max(0, current - _stat("inactive_file"))
    some, full = _stalls()
    found = Memory(_number(CGROUP / "memory.max"), used, some, full)
    with _lock:
        _memory = (now, found)
    return found


def note_slow_health() -> None:
    global _slow_until
    with _lock:
        _slow_until = time.monotonic() + SLOW_HEALTH_SECONDS


def step(config: Any) -> int:
    settings = config.upkeep
    if not settings.enabled:
        return 0
    found = memory()
    level = 0
    percent = found.percent
    if percent is not None and percent >= settings.memory_percent:
        level = min(4, 1 + int((percent - settings.memory_percent) // 3))
    for threshold, at_least in ((10.0, 1), (20.0, 2), (40.0, 3)):
        if found.stalled >= threshold:
            level = max(level, at_least)
    if found.blocked >= 20.0:
        level = 4
    room = machine()
    if room is not None:
        left = 100.0 * room[1] / room[0]
        for threshold, at_least in ((8.0, 1), (5.0, 2), (3.0, 4)):
            if left < threshold:
                level = max(level, at_least)
    if database_recovering():
        level = max(level, 1)
    global _last_step, _from_disk_until
    with _lock:
        now = time.monotonic()
        level = max(level, 1) if now < _slow_until else level
        _last_step = level
        if level >= 3:
            _from_disk_until = now + FROM_DISK_SECONDS
    return level


def last_step() -> int:
    return _last_step


def vectors_from_disk() -> bool:
    return time.monotonic() < _from_disk_until


def scaled(config: Any, amount: int) -> int:
    return max(1, amount // 2) if step(config) >= 2 else amount


MEMINFO = Path("/proc/meminfo")
RECOVERY_SECONDS = 300.0
_database = {"down": False, "since": 0.0, "recovered": 0.0}


def machine() -> tuple[int, int] | None:
    values: dict[str, int] = {}
    try:
        for line in MEMINFO.read_text().splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemTotal", "MemAvailable"):
                values[name] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    if len(values) < 2:
        return None
    return values["MemTotal"], values["MemAvailable"]


def database_answered(answered: bool) -> bool:
    now = time.monotonic()
    with _lock:
        if not answered:
            began = not _database["down"]
            _database.update(down=True, recovered=0.0)
            if began:
                _database["since"] = now
            return began
        if _database["down"]:
            _database.update(down=False, recovered=now)
        elif _database["recovered"] and now - _database["recovered"] >= RECOVERY_SECONDS:
            _database["recovered"] = 0.0
            return True
        return False


def database_down() -> bool:
    with _lock:
        return bool(_database["down"])


def database_recovering() -> bool:
    with _lock:
        return bool(_database["down"] or _database["recovered"])


def lanes(config: Any, amount: int) -> int:
    if database_down():
        return 0
    return max(1, amount // 2) if step(config) >= 1 else amount
