from __future__ import annotations

from dataclasses import dataclass, field, fields

from pheasant.config.model import ModelMixin

_ZERO_ALLOWED = frozenset({"join_seconds", "trial_hours", "notice_share"})


@dataclass
class AgentsSettings(ModelMixin):
    enabled: bool = False
    schedules_enabled: bool = False
    trial_hours: float = 24.0
    join_seconds: float = 120.0
    max_jobs_per_change: int = 20
    max_documents_per_sync: int = 200
    max_event_age_hours: float = 24.0
    max_cause_depth: int = 2
    jobs_per_person_per_hour: int = 4
    schedules_per_person: int = 15
    workspace_schedules: bool = False
    schedules_per_workspace: int = 30
    jobs_per_workspace_per_hour: int = 8
    workspace_daily_limit: float = 2.0
    workspace_takeover_days: float = 7.0
    schedules_act: bool = False
    schedule_steps: int = 5
    schedule_days: float = 90.0
    schedule_delete_hours: float = 24.0
    code_runs_per_person_per_hour: int = 30
    max_running: int = 2
    retry_seconds: list[float] = field(default_factory=lambda: [60.0, 300.0])
    pause_after_failures: int = 3
    job_seconds: float = 600.0
    claim_seconds: float = 60.0
    item_limit: float = 0.25
    scheduled_run_limit: float = 0.50
    person_daily_limit: float = 1.0
    person_weekly_limit: float = 5.0
    monthly_limit: float = 50.0
    notice_share: float = 0.8
    ready_items_per_day: int = 3
    speech_minutes_per_day: float = 30.0
    finding_unused_days: int = 28
    space_idle_hours: float = 24.0
    claim_minutes: float = 15.0
    session_words_days: int = 90
    approval_hours: float = 24.0
    hold_days: float = 14.0
    delete_batch: int = 500
    second_press: bool = True
    tab_actions_first: bool = False
    first_step_early: bool = False
    keys_delete_at_once: bool = True
    tools_delete_at_once: bool = False
    runs_per_person: int = 4
    own_agent_addresses: bool = False
    own_agent_tools: bool = False

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if value < 0 or (value == 0 and item.name not in _ZERO_ALLOWED):
                raise ValueError(f"agents.{item.name} must be more than 0")
        if any(float(wait) < 0 for wait in self.retry_seconds):
            raise ValueError("agents.retry_seconds cannot hold a negative wait")
        if self.notice_share > 1:
            raise ValueError("agents.notice_share must be between 0 and 1")

        if not 7 <= self.session_words_days <= 365:
            raise ValueError("agents.session_words_days must be between 7 and 365")

    @property
    def tries(self) -> int:
        return len(self.retry_seconds) + 1
