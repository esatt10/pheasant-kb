from __future__ import annotations

from pheasant.extensions import ChatAction, installed_extensions
from pheasant.services import agent_wiki

BUILT_IN: dict[str, ChatAction] = {one.name: one for one in agent_wiki.ACTIONS}


def offered() -> dict[str, ChatAction]:
    added = {
        f"{extension.id}.{action.name}": action
        for extension in installed_extensions()
        for action in extension.chat_actions
    }
    return {**BUILT_IN, **added}
