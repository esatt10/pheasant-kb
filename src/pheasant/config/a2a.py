from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class A2ASettings(ModelMixin):
    enabled: bool = True
    public_url: str | None = None
    max_running_tasks: int = 8
    max_waiting_tasks: int = 256
    tasks_per_minute: int = 60
    task_retention_days: int = 7
    question_chars: int = 4000
    card_max_age_seconds: int = 300
    signing_key_env: str = "PHEASANT_A2A_SIGNING_KEY"
    push_timeout_seconds: float = 10.0
    push_attempts: int = 3

    def __post_init__(self) -> None:
        for name in ("max_running_tasks", "max_waiting_tasks", "task_retention_days"):
            if int(getattr(self, name)) < 1:
                raise ValueError(f"server.a2a.{name} must be at least 1")
        if not 1 <= int(self.push_attempts) <= 10:
            raise ValueError("server.a2a.push_attempts is between 1 and 10")
        if not 1 <= float(self.push_timeout_seconds) <= 30:
            raise ValueError("server.a2a.push_timeout_seconds is between 1 and 30")
