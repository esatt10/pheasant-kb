from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pheasant.upkeep import measure, pressure, rules

GB = 1024**3


def report(config: Any, config_path: str | Path) -> list[str]:
    pressure.configure(config_path)
    out = [
        f"{disk.label}: {disk.percent:.0f}% full, {disk.free / GB:.1f} GB left "
        f"({pressure.level_of(disk, config.upkeep.disk)})"
        for disk in pressure.disks(config, fresh=True)
    ]
    room = pressure.machine()
    if room is not None:
        out.append(f"Memory: {(room[0] - room[1]) / GB:.1f} of {room[0] / GB:.1f} GB in use")
    return out + _database(config)


def _database(config: Any) -> list[str]:
    from pheasant.persistence import workspace_scope
    from pheasant.persistence.state_store import StateStore

    try:
        state = StateStore.from_config(config)
    except Exception as exc:  # noqa: BLE001 - the answer is that it does not answer
        return [f"Database: not answering ({type(exc).__name__})"]
    try:
        with workspace_scope.pool(), workspace_scope.system():
            state.rows("SELECT 1 AS ok", ())
            out = ["Database: answering"]
            env = rules.Env(config, state, datetime.now(UTC))
            stuck = measure.stuck_requests(state, config.upkeep.stuck_minutes, env.now)
            out.append(f"Stuck requests: {len(stuck)}")
            out += [
                f"{kind['label']}: {kind['bytes'] / 1024**2:.0f} MB"
                for kind in measure.storage(env)
            ]
            return out
    except Exception as exc:  # noqa: BLE001 - the answer is that it does not answer
        return [f"Database: not answering ({type(exc).__name__})"]
    finally:
        state.close()
