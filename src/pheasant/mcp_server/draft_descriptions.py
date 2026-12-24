from __future__ import annotations

DRAFT_TOOLS: dict[str, str] = {
    "create_draft": (
        "Start a document grounded in this knowledge base, or shape one.\n"
        "\n"
        "request says what to write and for whom. Returns up to three questions,\n"
        "a creativity setting, the assumptions made and an outline with the\n"
        "passages behind each section. Nothing is written until\n"
        "write_draft_section, unless skip_questions is true. Ask the person the\n"
        "questions, then call again with draft_id and answers {intent, reader,\n"
        "scope, latitude} and, to change the sections, outline [{id, title, job}].\n"
        "intent: decide, agree, brief, do, understand, look_up, weigh or trace.\n"
        "latitude: strict (only what passages say), minimal, moderate or creative;\n"
        "what is added is marked as not cited. A stricter level lists would_remove\n"
        "until confirm is true. text seeds the draft from something already written.\n"
        "source_names and path_prefix limit what it reads."
    ),
    "get_draft": (
        "One draft: sections, sentences with their state, sources, what is not ready\n"
        "and follow-ups. Without draft_id, the recent drafts. full adds passage text\n"
        "and claims."
    ),
    "write_draft_section": (
        "Approve the outline and write the draft, or write one section again.\n"
        "\n"
        "Without section every empty section is written; with it, that one. Runs in\n"
        "the background unless wait is true: follow job_id with get_job, or\n"
        "get_draft until status is ready. markdown sets a section's text instead:\n"
        "end a sentence with [n] to cite source n. A sentence without one is marked\n"
        "as added, not cited, and must fit the draft's latitude; pass\n"
        "written_by=person only for the person's own words. additions_only adds\n"
        "marked ideas to a section and leaves its text."
    ),
    "check_draft": (
        "Check every sentence against the passages it cites.\n"
        "\n"
        "Returns needs_work (sentences partly backed, not backed or whose source\n"
        "changed, with why), the ready-when rules missed, gaps, conflicts between\n"
        "sources and follow_ups. Fix with fix_sentence and check again; unchanged\n"
        "sentences are not checked twice. claims adds each claim, verdict and quote."
    ),
    "fix_sentence": (
        "Fix one sentence of a draft.\n"
        "\n"
        "action: trim (to what its source says), find_support (cite a passage that\n"
        "backs it), rewrite (needs instruction), edit (needs text; [n] cites), mine\n"
        "(the person's own view; ask them first), remove, or undo (the draft's last\n"
        "change, no sentence_id)."
    ),
    "export_draft": (
        "The draft as md, json, html, pdf, docx, pptx or zip; binary formats come as\n"
        "base64. save_version also keeps all six files with the artifact and indexes\n"
        "one copy, which leaves out added and unbacked sentences."
    ),
}
