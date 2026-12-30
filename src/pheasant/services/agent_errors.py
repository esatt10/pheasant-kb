from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "AgentsNotReady",
    "ChangedSince",
    "ClaimLost",
    "FindingChanged",
    "FindingNotFound",
    "ApprovalNotFound",
    "ApprovalSettled",
    "HoldNotFound",
    "OwnAddressOff",
    "OwnToolsOff",
    "PersonNeeded",
    "RunLimit",
    "RunNotFound",
    "RunSettled",
    "ListNotFound",
    "SetNotFound",
    "SetChanged",
    "SetBroken",
    "SetNameTaken",
    "SetLimit",
    "SetNeedsValue",
    "NothingToDo",
    "PageItemNotFound",
    "ListSettled",
    "StillLeaving",
    "JobClosed",
    "JobSpaceNotFound",
    "PreparedItemChanged",
    "PreparedItemNotFound",
    "ReasonNeeded",
    "RecordUnavailable",
    "ScheduleChanged",
    "ScheduleLimit",
    "ScheduleNotFound",
    "ScheduleStepLimit",
    "SchedulesOnlyRead",
    "WorkspaceAgentLimits",
    "SessionElsewhere",
    "SessionNeeded",
    "SessionNotFound",
    "SettingLocked",
    "StepNotFound",
    "StepSettled",
    "WikiOff",
    "WikiPageNotFound",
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


class ScheduleStepLimit(ServiceError):
    status = 409
    code = "SCHEDULE_STEP_LIMIT"

    def __init__(self, asked: int, most: int) -> None:
        super().__init__(f"A schedule does at most {most} things. This one has {asked}.")


class SchedulesOnlyRead(ServiceError):
    status = 409
    code = "SCHEDULES_ONLY_READ"

    def __init__(self) -> None:
        super().__init__(
            "Schedules only read and report in this install. An Admin can let them change "
            "things in Admin, Agents, Schedules."
        )


class WorkspaceAgentLimits(ServiceError):
    status = 403
    code = "WORKSPACE_AGENT_LIMITS"

    def __init__(self, what: str) -> None:
        super().__init__(
            f"The Workspace agent may not do this: {what}. An Admin ticks it on Scheduled, "
            "Workspace."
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


class ApprovalNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_APPROVAL"

    def __init__(self, approval: str) -> None:
        super().__init__(f"Nothing with the id {approval} waits for you")


class ApprovalSettled(ServiceError):
    status = 409
    code = "APPROVAL_SETTLED"

    def __init__(self, state: str) -> None:
        said = {
            "done": "This was done already. Nothing is done twice.",
            "declined": "This was declined, so nothing is done.",
            "lapsed": "This card is out of date, so nothing was done. Ask again.",
            "running": "This is being done now.",
        }
        super().__init__(said.get(state, "This card cannot be used again."))


class PersonNeeded(ServiceError):
    status = 403
    code = "PERSON_NEEDED"

    def __init__(self, link: str = "") -> None:
        where = f" Open {link}" if link else " Open pheasant"
        super().__init__(
            f"Only a signed-in person can approve this; a key or another agent cannot.{where} "
            "and press it there."
        )


class HoldNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_HELD_ITEM"

    def __init__(self, hold_id: str) -> None:
        super().__init__(f"Nothing you deleted is held under {hold_id}")


class StillLeaving(ServiceError):
    status = 409
    code = "STILL_LEAVING"
    retryable = True

    def __init__(self, label: str) -> None:
        super().__init__(f"{label} is still being taken out. Bring it back in a minute.")


class ChangedSince(ServiceError):
    status = 409
    code = "CHANGED_SINCE"

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} was changed again since, so it is left as it is now.")


class RunNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_AGENT_RUN"

    def __init__(self, run: str) -> None:
        super().__init__(f"You have no agent run {run}")


class PageItemNotFound(ServiceError):
    status = 404
    code = "PAGE_ITEM_NOT_FOUND"

    def __init__(self) -> None:
        super().__init__("The page names something that is not here, or that you cannot open.")


class SetNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_ACTION_SET"

    def __init__(self, named: str) -> None:
        super().__init__(f"You have no set called “{named}”.")


class SetChanged(ServiceError):
    status = 409
    code = "ACTION_SET_CHANGED"

    def __init__(self) -> None:
        super().__init__("This set was changed since you opened it. Open it again first.")


class SetBroken(ServiceError):
    status = 409
    code = "ACTION_SET_BROKEN"

    def __init__(self, name: str, why: str) -> None:
        super().__init__(f"The set {name} does not run: {why} Look at it and save it again.")


class SetNameTaken(ServiceError):
    status = 409
    code = "ACTION_SET_NAME_TAKEN"

    def __init__(self, name: str) -> None:
        super().__init__(f"You already have a set called {name}. Pick another name.")


class SetLimit(ServiceError):
    status = 409
    code = "ACTION_SET_LIMIT"

    def __init__(self, most: int) -> None:
        super().__init__(f"You keep {most} sets, which is the most. Put one away first.")


class SetNeedsValue(ServiceError):
    status = 422
    code = "ACTION_SET_NEEDS_VALUE"

    def __init__(self, name: str, labels: list[str]) -> None:
        wanted = " and ".join(labels)
        super().__init__(f"Say which {wanted} {name} is for, or open one first.")
        self.needs = labels


class NothingToDo(ServiceError):
    status = 422
    code = "NOTHING_TO_DO"

    def __init__(self, label: str) -> None:
        super().__init__(f"There is nothing to do: I found none of {label}.")


class ListNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_STEP_LIST"

    def __init__(self, list_id: str) -> None:
        super().__init__(f"Unknown list of steps: {list_id}")
        self.list_id = list_id


class ListSettled(ServiceError):
    status = 409
    code = "STEP_LIST_SETTLED"

    def __init__(self, state: str) -> None:
        now = {"working": "It is still at work.", "done": "It is done already."}
        super().__init__(now.get(state, "It has nothing left to do."))
        self.state = state


class RunSettled(ServiceError):
    status = 409
    code = "RUN_SETTLED"

    def __init__(self, state: str) -> None:
        super().__init__(f"This run is {state}, so that is not possible.")


class RunLimit(ServiceError):
    status = 429
    code = "RUN_LIMIT"
    retryable = True

    def __init__(self, most: int) -> None:
        super().__init__(f"Your agent does {most} things at once. Wait for one or stop one.")


class OwnAddressOff(ServiceError):
    status = 409
    code = "OWN_ADDRESS_OFF"

    def __init__(self) -> None:
        super().__init__(
            "Agent addresses for people are off here. An Admin can switch them on in Admin."
        )


class OwnToolsOff(ServiceError):
    status = 409
    code = "OWN_TOOLS_OFF"

    def __init__(self) -> None:
        super().__init__(
            "Your agent over MCP is off here. An Admin can switch it on in Admin, "
            "Agents and schedules."
        )


class WikiPageNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_WIKI_PAGE"

    def __init__(self, slug: str) -> None:
        super().__init__(f"This wiki has no page {slug!r}")


class WikiOff(ServiceError):
    status = 409
    code = "WIKI_OFF"

    def __init__(self) -> None:
        super().__init__(
            "The wiki is off here. An Admin can turn it on in Admin > Knowledge bases > Wiki."
        )
