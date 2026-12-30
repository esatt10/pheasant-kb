from __future__ import annotations

WORK_TOOLS: dict[str, str] = {
    "get_brief": (
        "Call this first. What the knowledge base already knows about a task: confirmed findings, "
        "what was tried, open disagreements, and changes after `since` (ISO time). About 1,500 "
        "tokens, no model. Empty text comes with a reason."
    ),
    "leave_findings": (
        "Leave what you learned for the next agent. Each finding is {text, kind, evidence, "
        "reason}: kind is fact, decision, dead_end or how_to; evidence is [{source, path, quote}] "
        "and is required. A person confirms it before others see it."
    ),
    "flag_finding": (
        "Say a shared finding is wrong or out of date, and why. It leaves briefs until a person "
        "looks."
    ),
    "open_job": (
        "Open a job for several agents, split into parts, or join one with `job`. Returns the "
        "brief, the parts and the findings left so far. close=true ends it."
    ),
    "claim_work": (
        "Take the next open part of a job; no one else gets it. Finish with that part, its epoch, "
        "done=true and a result, and the next part comes back. The epoch without done extends "
        "the claim."
    ),
    "list_changes": (
        "Changed documents and findings since `cursor` (the last call's `next`). kinds: "
        "documents, findings, watches, drafts, gaps, conflicts, schedules."
    ),
    "who_relies_on": (
        "What uses a document: drafts, watched questions, saved answers, findings and agent "
        "briefs that cite it, and whether it changed since. Only what the caller may open is named."
    ),
    "list_findings": (
        "Findings by state: proposed (waiting for a person), shared, needs_a_look, expired or "
        "rejected, with who left each and what it cites."
    ),
    "list_prepared": (
        "What is ready for the caller, the digest and what stayed quiet, each with why, and the "
        "agent's limits. Only the person can use an item, in Watches."
    ),
    "talk_to_agent": (
        "Say something to the person's agent in plain words: a question, what is ready, their "
        "tasks or results, or a new task with its timing. Returns typed parts and the same as "
        "text. Only the person can use an item, resume the agent or save a task. With "
        "knowledge_base (or scope=knowledge_base) it works only there; otherwise in every one "
        "you can open, or start the text with In <name>: to pick one. The reply names its session; "
        'send it back to go on. settings changes that session, such as {"web": "on"}. page says '
        "what “this” is, such as sources/source/handbook."
    ),
    "pause_agent": (
        "Pause the caller's own automatic work before its next step, and say what is still "
        "running. Only the person can resume it, in Watches."
    ),
    "create_schedule": (
        "Propose a task to do later or again, in plain words with the timing in them. The first "
        "call returns how it was understood; call again with that card's confirm to propose it. "
        "It runs once the person saves it on the Scheduled page. workspace: one the "
        "Workspace agent runs, for an Admin."
    ),
    "list_schedules": "The caller's scheduled tasks: what, when, state, next run and last run.",
    "update_schedule": (
        "Pause one of the caller's scheduled tasks, for the version you read. Resuming, changing "
        "or approving one is for the person, on the Scheduled page."
    ),
    "run_schedule": "Run one of the caller's active scheduled tasks now.",
    "get_schedule_results": "Past results of one scheduled task, newest first, with sources.",
    "read_aloud": (
        "Make a link that reads something aloud to the caller, once, within minutes. Send text, "
        "or name an item: kind artifact, prepared, or scheduled (id is schedule/run)."
    ),
    "list_voices": "The voices read_aloud can use, and the default.",
    "review_finding": (
        "Reject a finding that a person says is wrong, for the version they read, with the reason. "
        "Only a person can confirm one, in Artifacts, Slack or Teams."
    ),
}

WORK_RESOURCES: dict[str, str] = {
    "finding": "One finding: its state, its evidence and who decided it. Subscribe to hear of a "
    "change.",
    "brief": "A brief you asked for, made again now. Subscribe to hear when a page it cites "
    "changes.",
}
