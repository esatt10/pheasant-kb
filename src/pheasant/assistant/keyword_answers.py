"""The keywords answered without a search: ``@remove``, ``@unwatch``, ``@web on``, an extension's.

Each is the chat's spelling of an operation the service layer hands in as a
callable (``remove``, ``unwatch``, ``run``), so the answering pipeline imports
no service and no extension. None of them searches, rewrites the question or
calls a model; this module only picks which one the message's first words
name and says which payload key its structured result goes under.
"""

from __future__ import annotations

from typing import Any


def handles(directives: Any) -> bool:
    """Whether the message's keywords ask for one of these instead of a search."""

    return (
        directives.remove is not None
        or directives.command is not None
        or directives.watch == "unwatch"
        or getattr(directives, "web_switch", None) is not None
    )


def answer(
    directives: Any,
    question: str,
    *,
    previous: str | None,
    current_document: str | None,
    remove: Any,
    unwatch: Any,
    run: Any,
    report: Any,
    web: Any = None,
) -> tuple[Any, dict[str, Any]]:
    """The ``WorkflowResult``, and the payload entry its structured result adds."""

    if getattr(directives, "web_switch", None) is not None:
        from pheasant.assistant.web_switch_answer import answer as answer_web

        result, extra = answer_web(directives.web_switch, switch=web, report=report)
        key = "web"
    elif directives.command is not None:
        from pheasant.assistant.command_answer import answer as answer_command

        result, extra = answer_command(directives.command or "", question, run=run, report=report)
        key = "extension"
    elif directives.watch == "unwatch":
        from pheasant.assistant.watch_answer import answer as answer_unwatch

        result, extra = answer_unwatch(question, previous=previous, unwatch=unwatch, report=report)
        key = "unwatch"
    else:
        from pheasant.assistant.remove_answer import answer as answer_removal

        result, extra = answer_removal(
            directives.remove or (),
            current_document=current_document if directives.scope == "document" else None,
            remove=remove,
            report=report,
        )
        key = "archive"
    return result, ({key: extra} if extra is not None else {})
