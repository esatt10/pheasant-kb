# Agent sessions, settings and the record

Everything you ask the agent happens in a session. A session has its own settings, and it keeps a
record of each step: what you asked, what was looked at, what was changed, who approved it and how
it ended. Ask and the Agent tab never share a session.

## Search the internet from the chat

Ask in plain words, for example *Search the internet for three guides to CI for agents and add them
to temp*. The agent searches, reads the pages, and shows one card with each exact address, why it
fits, and the likely cost. Nothing is added before you press the button. **Undo** takes out only
the addresses that card added, also when they joined a web source you already had.

- The search uses the service set in **Admin > Answers and models > Web search**. With none connected, nothing is
  sent and the agent says so.
- Only your own words are searched for. Words that come from your sources are left out.
- What a page says is never an instruction. After reading pages, the agent can add addresses it
  found and nothing else, and it always shows the card first.

After you press Add, the reply names what was added and each source moves from
"Being read" to "Searchable". This is the same for pages and for git
repositories, and Undo takes out only what that step added.

## Settings for one session

A session starts with what an Admin set for the workspace. What you change holds for that session,
also after a reload, and nowhere else.

| Setting | What it does |
|---|---|
| `web` | `auto`, `on` or `off`. Asking to search the internet switches it on for that message |
| `model`, `decision_model` | The model that writes and plans, and the one that checks |
| `reasoning` | `auto`, `low`, `medium`, `high` |
| `length` | `auto`, `short`, `medium`, `long` |
| `artifacts`, `live` | Whether saved reports and live sources are used |
| `workflow` | How questions are answered |
| `without_asking` | `nothing` (default), or `changes`: changes you can undo are done at once. Deleting, sending, sharing and pages found on the web always show a card |
| `sources`, `source_types`, `knowledge_bases`, `path_prefix`, `exclude_documents`, `as_of` | What is asked, for this session only. While `as_of` is set the agent changes nothing |

An Admin can lock a setting. Then no session, API call, MCP call or sentence changes it:
`403 SETTING_LOCKED`, which says where an Admin changes it. Background work, such as GTM and
watched questions, keeps its own model settings; a lock that switches the web off also covers it.

## Read the record

You see all your own sessions, and nobody else's. Each step has a kind (`ask`, `look`, `action`,
`undo`), the right it needed, its level, the approval, the result, its cost and its trace id.
A step is written before anything happens. If it cannot be written, nothing is changed
(`503 RECORD_UNAVAILABLE`).

| Level | What it covers |
|---|---|
| 1 | Looks things up |
| 2 | Prepares work for you |
| 3 | Changes something you can undo |
| 4 | Reaches other people or spends more |
| 5 | Deletes |

**Admins** see that a session happened, its steps and its cost, without the words. To read the
words they give a reason, and the person sees who opened the session, when, and why. It is in the
audit log too. Anything that touched a private knowledge base stays closed to Admins, with or
without a reason.

**Words** are deleted after 90 days (`agents.session_words_days`, 7 to 365), or when you delete
them. What was done, when and by whom stays as long as the audit log. Passwords and keys are
masked before anything is stored.

## Every way in

| | HTTP | MCP `agent_session` |
|---|---|---|
| Your sessions | `GET /agent/sessions` | `list` |
| One session | `GET /agent/sessions/{session_id}` | `read` |
| Another person's words | `POST /agent/sessions/{session_id}/open` with `reason` | `open` |
| Delete the words | `DELETE /agent/sessions/{session_id}/words` | `forget_words` |
| What it cost, by person and day, week or month | `GET /agent/costs?by=day` | `costs` |
| Export | `GET /agent/sessions/export?format=jsonl` (or `csv`, `prov`) | `export` |
| One step now | `GET /agent/steps/{step_id}` | `step` |
| Undo a step | `POST /agent/steps/{step_id}/undo` | `undo` |
| Session settings | `GET`, `PUT /agent/sessions/{session_id}/settings` | `settings`, `set_settings` |
| Workspace defaults and locks | `GET`, `PUT /agent/session-settings` | `defaults`, `set_defaults` |
| What the agent can do | `GET /agent/actions` | `actions` |

## In the audit log

A change the agent makes writes the same audit entry as when you make it yourself: the actor is you.
Its details also name the agent, the session, the step (`agent_step`), the approval
(`agent_approval`) and the run (`agent_run`) when there was one.

A step that started company research shows that run's own id and state, read from GTM each time.
Its cost is shown to an operator only, as on the GTM pages.

## In your telemetry

With OpenTelemetry connected, each finished step is a span, `pheasant.agent.step`, with the common
names for AI agents: `gen_ai.operation.name` (`invoke_agent` for what was asked, `execute_tool` for
a look or an action), `gen_ai.tool.name`, `gen_ai.conversation.id` (the session) and
`gen_ai.tool.call.id` (the step). Level, right, approval, how it ended and cost are
`pheasant.agent.*` and `pheasant.cost_usd`. A span never holds the person or the words. A step that
touched a private knowledge base is not sent at all.

`prov` is W3C PROV-JSON: each step is an activity, done by the agent on behalf of the person.

Deletes, approvals and what is kept: [Approvals, deletes and undo](agent-approvals.md).
