from __future__ import annotations

from typing import Any

from pheasant.services import ServiceContext
from pheasant_capture.ai_history import settings
from pheasant_capture.service import _principal

OFF = (
    "Your AI history is off, so there is nothing to search. Switch a product on under "
    "Captures and research, AI history, Products."
)
ASK = "Write a question after @history, for example: @history what did I decide about the parser?"


def redirect(context: ServiceContext, text: str) -> dict[str, Any] | None:
    chosen = settings.load(context.state, _principal())
    if not chosen.get("source"):
        return None
    return {
        "question": text,
        "knowledge_base": str(chosen["knowledge_base"]),
        "knowledge_bases": None,
        "source_name": None,
        "source_names": None,
        "path_prefix": None,
        "exclude_documents": None,
        "current_document": None,
        "current_directory": None,
        "live": "exclude",
        "web": "off",
        "save": False,
        "filters": {"voices": None},
    }


def run(context: ServiceContext, request: Any) -> dict[str, Any]:
    chosen = settings.load(context.state, _principal())
    return {"answer": ASK if chosen.get("source") else OFF}
