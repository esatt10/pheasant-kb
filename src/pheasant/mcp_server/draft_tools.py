from __future__ import annotations

import base64
from typing import Any

from pheasant.mcp_server.draft_descriptions import DRAFT_TOOLS


def compact(draft: dict[str, Any]) -> dict[str, Any]:
    kept = {
        key: draft[key]
        for key in (
            "id",
            "title",
            "revision",
            "status",
            "problem",
            "writing",
            "knowledge_base",
            "form",
            "questions",
            "assumptions",
            "support",
            "ready",
            "follow_ups",
            "conflicts",
            "removed",
            "saved",
            "undo",
            "would_remove",
            "applied",
            "proposals",
            "refused",
            "job_id",
        )
        if draft.get(key) not in (None, [], {})
    }
    kept["sections"] = [
        {
            "id": section["id"],
            "title": section["title"],
            "heading": section["heading"],
            "job": section["job"],
            "passages": section["passages"],
            "support": section["support"],
            **({"gap": section["gap"]} if section.get("gap") else {}),
            "sentences": [
                {
                    "id": unit["id"],
                    "text": unit["text"],
                    "state": unit["state"],
                    "citations": unit["citations"],
                }
                for block in section["blocks"]
                for unit in block["sentences"]
            ],
        }
        for section in draft["sections"]
    ]
    kept["sources"] = [
        {key: source.get(key) for key in ("index", "source", "path", "section", "status")}
        for source in draft["sources"]
    ]
    return kept


class DraftTools:
    services: Any
    jobs: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def _drafting(self, principal: str | None) -> Any:
        from pheasant.services.draft_store import Caller

        return Caller(principal=principal, jobs=self.jobs, channel="mcp")

    def create_draft(
        self,
        knowledge_base: str,
        request: str = "",
        draft_id: str | None = None,
        answers: dict | None = None,
        latitude: str | None = None,
        outline: list | None = None,
        text: str | None = None,
        title: str | None = None,
        skip_questions: bool = False,
        wait: bool = False,
        confirm: bool = False,
        source_names: list[str] | None = None,
        path_prefix: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import drafts

        caller = self._drafting(principal)
        if draft_id is None:
            return compact(
                drafts.create(
                    self.services,
                    drafts.NewDraft(
                        request=request,
                        title=title,
                        text=text,
                        outline=outline,
                        answers=answers or {},
                        latitude=latitude,
                        skip_questions=skip_questions,
                        wait=wait,
                        within={"source_names": source_names, "path_prefix": path_prefix},
                    ),
                    caller,
                )
            )
        given = {**(answers or {}), **({"latitude": latitude} if latitude else {})}
        draft = drafts.get(self.services, draft_id, caller)
        if title:
            draft = drafts.retitle(self.services, draft_id, title, caller)
        if given:
            draft = drafts.answer(self.services, draft_id, given, caller, confirm=confirm)
        if outline:
            draft = drafts.outline(self.services, draft_id, outline, caller)
        return compact(draft)

    def get_draft(
        self,
        knowledge_base: str,
        draft_id: str | None = None,
        full: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import drafts

        caller = self._drafting(principal)
        if draft_id is None:
            return drafts.listing(self.services, caller)
        draft = drafts.get(self.services, draft_id, caller)
        return draft if full else compact(draft)

    def write_draft_section(
        self,
        knowledge_base: str,
        draft_id: str,
        section: str | None = None,
        markdown: str | None = None,
        heading: str | None = None,
        written_by: str = "pheasant",
        additions_only: bool = False,
        wait: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import drafts
        from pheasant.services.errors import InvalidRequest

        caller = self._drafting(principal)
        if markdown is None:
            return compact(
                drafts.write(
                    self.services,
                    draft_id,
                    caller,
                    sections=[section] if section else None,
                    additions_only=additions_only,
                    wait=wait,
                )
            )
        if not section:
            raise InvalidRequest("name the section this markdown is for")
        return compact(
            drafts.put_section(
                self.services,
                draft_id,
                section,
                markdown,
                caller,
                heading=heading,
                written_by=written_by,
            )
        )

    def check_draft(
        self,
        knowledge_base: str,
        draft_id: str,
        force: bool = False,
        claims: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import drafts

        found = drafts.check(self.services, draft_id, self._drafting(principal), force=force)
        if not claims:
            found.pop("sentences")
        return found

    def fix_sentence(
        self,
        knowledge_base: str,
        draft_id: str,
        action: str,
        sentence_id: str | None = None,
        text: str | None = None,
        instruction: str | None = None,
        written_by: str = "pheasant",
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import draft_fixes, drafts
        from pheasant.services.errors import InvalidRequest

        caller = self._drafting(principal)
        if action == "undo":
            return compact(drafts.undo(self.services, draft_id, caller))
        if not sentence_id:
            raise InvalidRequest("name the sentence to fix (sentence_id)")
        return draft_fixes.fix(
            self.services,
            draft_id,
            sentence_id,
            action,
            caller,
            text=text,
            instruction=instruction,
            written_by=written_by,
        )

    def export_draft(
        self,
        knowledge_base: str,
        draft_id: str,
        format: str = "md",  # noqa: A002 - the public parameter's name
        save_version: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import drafts

        caller = self._drafting(principal)
        saved = None
        if save_version:
            saved = drafts.save_version(self.services, draft_id, caller)["saved"]
        rendered = drafts.export(self.services, draft_id, caller, format)
        found = {
            "filename": rendered.filename,
            "media_type": rendered.media_type,
            **({"saved": saved} if saved else {}),
        }
        if rendered.media_type.startswith(("text/", "application/json")):
            return {**found, "content": rendered.content.decode("utf-8")}
        return {**found, "base64": base64.b64encode(rendered.content).decode("ascii")}


def register_draft_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=DRAFT_TOOLS["create_draft"])
    @anticipated
    def create_draft(
        knowledge_base: str,
        request: str = "",
        draft_id: str | None = None,
        answers: dict | None = None,
        latitude: str | None = None,
        outline: list | None = None,
        text: str | None = None,
        title: str | None = None,
        skip_questions: bool = False,
        wait: bool = False,
        confirm: bool = False,
        source_names: list[str] | None = None,
        path_prefix: str | None = None,
        principal: str | None = None,
    ) -> dict:
        return tools.create_draft(
            knowledge_base,
            request,
            draft_id=draft_id,
            answers=answers,
            latitude=latitude,
            outline=outline,
            text=text,
            title=title,
            skip_questions=skip_questions,
            wait=wait,
            confirm=confirm,
            source_names=source_names,
            path_prefix=path_prefix,
            principal=principal,
        )

    @mcp.tool(description=DRAFT_TOOLS["get_draft"])
    @anticipated
    def get_draft(
        knowledge_base: str,
        draft_id: str | None = None,
        full: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.get_draft(knowledge_base, draft_id, full=full, principal=principal)

    @mcp.tool(description=DRAFT_TOOLS["write_draft_section"])
    @anticipated
    def write_draft_section(
        knowledge_base: str,
        draft_id: str,
        section: str | None = None,
        markdown: str | None = None,
        heading: str | None = None,
        written_by: str = "pheasant",
        additions_only: bool = False,
        wait: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.write_draft_section(
            knowledge_base,
            draft_id,
            section=section,
            markdown=markdown,
            heading=heading,
            written_by=written_by,
            additions_only=additions_only,
            wait=wait,
            principal=principal,
        )

    @mcp.tool(description=DRAFT_TOOLS["check_draft"])
    @anticipated
    def check_draft(
        knowledge_base: str,
        draft_id: str,
        force: bool = False,
        claims: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.check_draft(
            knowledge_base, draft_id, force=force, claims=claims, principal=principal
        )

    @mcp.tool(description=DRAFT_TOOLS["fix_sentence"])
    @anticipated
    def fix_sentence(
        knowledge_base: str,
        draft_id: str,
        action: str,
        sentence_id: str | None = None,
        text: str | None = None,
        instruction: str | None = None,
        written_by: str = "pheasant",
        principal: str | None = None,
    ) -> dict:
        return tools.fix_sentence(
            knowledge_base,
            draft_id,
            action,
            sentence_id=sentence_id,
            text=text,
            instruction=instruction,
            written_by=written_by,
            principal=principal,
        )

    @mcp.tool(description=DRAFT_TOOLS["export_draft"])
    @anticipated
    def export_draft(
        knowledge_base: str,
        draft_id: str,
        format: str = "md",  # noqa: A002 - the public parameter's name
        save_version: bool = False,
        principal: str | None = None,
    ) -> dict:
        return tools.export_draft(
            knowledge_base,
            draft_id,
            format=format,
            save_version=save_version,
            principal=principal,
        )
