from __future__ import annotations

from typing import Any

from pheasant_capture.ai_history.model import Batch
from pheasant_capture.ai_history.readers import hooks

PRODUCT = "gemini-cli"
READER = "gemini-cli-hooks/1"
NAMES = {
    "BeforeAgent": "UserPromptSubmit",
    "AfterAgent": "Stop",
    "AfterTool": "PostToolUse",
}


def read(batch: Batch, event: dict[str, Any], hook: dict[str, Any], at: float) -> None:
    name = str(hook.get("hook_event_name") or "")
    given = {**hook, "hook_event_name": NAMES.get(name, name)}
    if name == "AfterAgent":
        given["last_assistant_message"] = hook.get("prompt_response")
        given.pop("prompt", None)
    hooks.read(batch, event, given, at)
