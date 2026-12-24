from __future__ import annotations

from typing import Any


def handles(directives: Any) -> bool:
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
    if getattr(directives, "web_switch", None) is not None:
        from pheasant.assistant.web_switch_answer import answer as answer_web

        result, extra = answer_web(directives.web_switch, switch=web, report=report)
        key = "web"
    elif directives.command is not None:
        from pheasant.assistant.command_answer import answer as answer_command

        result, extra = answer_command(directives.command or "", question, run=run, report=report)
        key = "extension"
        if extra is not None and "draft" in extra:
            return result, {key: extra, "draft": extra["draft"]}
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
