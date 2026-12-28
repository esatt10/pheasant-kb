from __future__ import annotations

from typing import Any

LEARNING_TOOLS: dict[str, str] = {
    "correct_answer": (
        "Propose the right answer when pheasant's was wrong. A person accepts it in pheasant; "
        "from then on search and answers use it. Pass the question, what was wrong, what is "
        "correct and the documents ({source, path}) it is about. target "
        "({extension, source, id, field}) proposes a new value for one field, such as a GTM "
        "company's. withdraw=<id> takes back a proposal."
    ),
    "list_corrections": (
        "The ledger of corrections: what was wrong, what is right, who said so and when it "
        "applied. state is active, proposed, replaced or undone. as_of reads it as it was then."
    ),
    "get_source_usage": (
        "How often each source was found by searches, used in answers and opened over the last "
        "days, with a daily trend. source_name lists its documents; path adds one document's "
        "log. sort: cited, found, opened, last_used or unused."
    ),
    "list_unanswered": (
        "Answers people marked unanswered, with who undid which and the web pages left out. "
        "Undo one with mark_unanswered(undo=true)."
    ),
}


def register_learning_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    from pheasant.services import corrections, document_uses, unanswered

    @mcp.tool(description=LEARNING_TOOLS["correct_answer"])
    @anticipated
    def correct_answer(
        correct: str = "",
        question: str | None = None,
        wrong: str | None = None,
        documents: list[dict[str, str]] | None = None,
        target: dict[str, str] | None = None,
        note: str | None = None,
        withdraw: str | None = None,
        knowledge_base: str | None = None,
    ) -> dict:
        if withdraw:
            return corrections.undo(tools.services, withdraw, knowledge_base, note, by_agent=True)
        return corrections.add(
            tools.services,
            corrections.CorrectionRequest(
                correct=correct,
                question=question,
                wrong=wrong,
                documents=tuple(documents or ()),
                target=target,
                note=note,
                channel="mcp",
                by_agent=True,
                knowledge_base=knowledge_base,
            ),
        )

    @mcp.tool(description=LEARNING_TOOLS["list_corrections"])
    @anticipated
    def list_corrections(
        state: str | None = None,
        source_name: str | None = None,
        path: str | None = None,
        as_of: str | None = None,
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        query = corrections.CorrectionQuery(
            state, source_name, path, as_of, limit, offset, knowledge_base
        )
        return corrections.listing(tools.services, query)

    @mcp.tool(description=LEARNING_TOOLS["get_source_usage"])
    @anticipated
    def get_source_usage(
        source_name: str | None = None,
        path: str | None = None,
        days: int = 30,
        sort: str = "cited",
        limit: int = 50,
        offset: int = 0,
        knowledge_base: str | None = None,
    ) -> dict:
        query = document_uses.UseQuery(source_name, path, days, sort, limit, offset, knowledge_base)
        return document_uses.usage(tools.services, query)

    @mcp.tool(description=LEARNING_TOOLS["list_unanswered"])
    @anticipated
    def list_unanswered(
        undone: bool | None = None, limit: int = 50, knowledge_base: str | None = None
    ) -> dict:
        query = unanswered.MarkQuery(undone, limit, knowledge_base)
        return unanswered.marks(tools.services, query)
