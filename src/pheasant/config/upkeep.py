from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin


@dataclass
class UpkeepDiskSettings(ModelMixin):
    tidy_percent: float = 80.0
    pause_percent: float = 90.0
    refuse_percent: float = 95.0
    refuse_free_gb: float = 5.0
    lift_points: float = 5.0
    days_left: int = 14


@dataclass
class UpkeepSettings(ModelMixin):
    enabled: bool = True
    measure_seconds: float = 300.0
    round_seconds: float = 900.0
    round_budget_seconds: float = 60.0
    turn_seconds: float = 2.0
    batch_ms: float = 200.0
    hold_days: int = 14
    unused_hours: float = 24.0
    preview_days: int = 7
    sync_event_days: int = 14
    link_repair_days: int = 7
    history_daily: int = 7
    history_weekly: int = 4
    stuck_minutes: float = 10.0
    repair_tries: int = 3
    restart_when_stuck: bool = False
    restarts_per_hour: int = 3
    memory_percent: float = 85.0
    disk: UpkeepDiskSettings = field(default_factory=UpkeepDiskSettings)
