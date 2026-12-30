from __future__ import annotations

from pheasant.extensions import ChatAction, installed_extensions
from pheasant.services import (
    agent_admin,
    agent_combined,
    agent_health,
    agent_media,
    agent_outside,
    agent_packs,
    agent_saved,
    agent_sets,
    agent_sources,
    agent_wiki,
)

BUILT_IN: dict[str, ChatAction] = {
    one.name: one
    for module in (
        agent_wiki,
        agent_media,
        agent_sources,
        agent_outside,
        agent_saved,
        agent_sets,
        agent_combined,
        agent_packs,
        agent_admin,
        agent_health,
    )
    for one in module.ACTIONS
}


def offered() -> dict[str, ChatAction]:
    added = {
        f"{extension.id}.{action.name}": action
        for extension in installed_extensions()
        for action in extension.chat_actions
    }
    return {**BUILT_IN, **added}
