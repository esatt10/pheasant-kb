from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "AgentsNotReady",
    "ClaimLost",
    "FindingChanged",
    "FindingNotFound",
    "JobClosed",
    "JobSpaceNotFound",
    "PreparedItemChanged",
    "PreparedItemNotFound",
    "ReasonNeeded",
    "RecordUnavailable",
    "ScheduleChanged",
    "ScheduleLimit",
    "ScheduleNotFound",
    "SessionElsewhere",
    "SessionNeeded",
    "SessionNotFound",
    "SettingLocked",
    "StepNotFound",
    "StepSettled",
]


class AgentsNotReady(ServiceError):
    status = 409
    code = "AGENTS_NOT_READY"


class FindingNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_FINDING"

    def __init__(self, finding_id: str) -> None:
        super().__init__(f"Unknown finding: {finding_id}")
        self.finding_id = finding_id


class FindingChanged(ServiceError):
    status = 409
    code = "FINDING_CHANGED"

    def __init__(self, finding_id: str) -> None:
        super().__init__(
            f"{finding_id} changed since you read it, or was already decided: "
            "read it again and decide on what it says now"
        )
        self.finding_id = finding_id


class JobSpaceNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_AGENT_JOB"

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Unknown job: {job_id}")
        self.job_id = job_id


class JobClosed(ServiceError):
    status = 409
    code = "AGENT_JOB_CLOSED"

    def __init__(self, job_id: str) -> None:
        super().__init__(f"{job_id} is closed; open a new job")
        self.job_id = job_id


class ClaimLost(ServiceError):
    status = 409
    code = "CLAIM_LOST"

    def __init__(self, job_id: str, part: int) -> None:
        super().__init__(
            f"part {part} of {job_id} is no longer yours: the claim ran out or it is finished"
        )
        self.job_id, self.part = job_id, part


class PreparedItemNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_PREPARED_ITEM"

    def __init__(self, item_id: str) -> None:
        super().__init__(f"Nothing prepared for you has the id {item_id}")


class PreparedItemChanged(ServiceError):
    status = 409
    code = "PREPARED_ITEM_CHANGED"

    def __init__(self, item_id: str) -> None:
        super().__init__(
            f"{item_id} is finished or has changed since you opened it; read it again first"
        )


class ScheduleNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_SCHEDULE"

    def __init__(self, schedule_id: str) -> None:
        super().__init__(f"You have no scheduled task {schedule_id}")


class SessionNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_SESSION"

    def __init__(self, session: str) -> None:
        super().__init__(f"You have no agent session {session}")


class SessionElsewhere(ServiceError):
    status = 409
    code = "SESSION_ELSEWHERE"

    def __init__(self, session: str) -> None:
        super().__init__(f"{session} belongs to the other chat. Start a new session here.")


class SessionNeeded(ServiceError):
    status = 422
    code = "SESSION_NEEDED"

    def __init__(self) -> None:
        super().__init__("Name the session this was shown in; the agent's reply carries it.")


class StepNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_STEP"

    def __init__(self, step: str) -> None:
        super().__init__(f"You have no agent step {step}")


class StepSettled(ServiceError):
    status = 409
    code = "CANNOT_UNDO"

    def __init__(self, undone: bool) -> None:
        super().__init__("This was undone already." if undone else "This cannot be undone here.")


class RecordUnavailable(ServiceError):
    status = 503
    code = "RECORD_UNAVAILABLE"
    retryable = True

    def __init__(self) -> None:
        super().__init__("This could not be recorded, so nothing was done. Try again.")


class ReasonNeeded(ServiceError):
    status = 422
    code = "REASON_NEEDED"

    def __init__(self) -> None:
        super().__init__("Give a reason of 8 to 400 characters. The person can read it.")


class SettingLocked(ServiceError):
    status = 403
    code = "SETTING_LOCKED"

    def __init__(self, label: str, value: str) -> None:
        super().__init__(
            f"{label} is locked to {value} here. An Admin can change that in Admin > Agents."
        )


class ScheduleLimit(ServiceError):
    status = 409
    code = "SCHEDULE_LIMIT"

    def __init__(self, held: int, most: int) -> None:
        self.held, self.most = held, most
        super().__init__(f"You use {held} of {most}. Delete or merge one first.")


class ScheduleChanged(ServiceError):
    status = 409
    code = "SCHEDULE_CHANGED"
