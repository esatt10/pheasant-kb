# Approvals, deletes and undo

Your agent prepares; you press. Anything that deletes, reaches other people or
spends waits as an **approval** until you decide.

## What a card holds

A card names the exact things it will change. For a delete it lists every item
with the version you were shown, however many there are, and says how long they
are kept. It works once and lapses after 24 hours (`agents.approval_hours`).

Only you, **signed in to pheasant**, can press a delete or anything at the same
level. An access key, another agent, an MCP client and an A2A caller get the
card's link instead and `403 PERSON_NEEDED` if they try. On an install with no
sign-in, the region's own key counts as the person.

A card with several steps can hold up to three presses: one for what you can undo, a second for
steps that cost money or reach other people (`agents.second_press`), and one for each delete. See
[Several steps and sets](action-sets.md).

## Deleting several things at once

> delete every PDF in Q3 launch nobody opened in 90 days

One card names them all. More than 500 (`agents.delete_batch`) goes in numbered
parts, one press each. When you press, each item is looked at again: one that
changed or went away since is left alone and named in the answer. If the server
stops halfway, press again. It goes on where it was and repeats nothing.

## Kept for 14 days

What you delete leaves search and answers at once and is kept for 14 days
(`agents.hold_days`): documents, uploads, sources, saved reports and knowledge
bases. Bring it back from the card, the session's step, or the list of what is
held. AI history, trail and captures are the exception: forgetting them is
final, and the card says so.

A knowledge base that is already "(being removed)" can be deleted without the
rest of the wait: ask again, by name or "remove all KBs that are being removed".
The card says **Delete for good** and that it cannot be undone, and only an Admin
can press it. If the same ask also matches one still in use, that one gets the
ordinary card and its 14 days.

## Follow a request instead of waiting

`POST /agent/runs` starts one and `GET /agent/runs/{id}?wait=30` follows it. Its
state is `queued`, `working`, `waiting` (with the approval's link), `done`,
`failed`, `stopped` or `interrupted` (the server restarted; resume it). A stop
takes effect before the next step.

## An address for your own agent

Where an Admin allows it (`agents.own_agent_addresses`, off), you can switch on a
private A2A address. It speaks as you, with your rights. Everyone else gets the
same "not found" as for an address that never existed. What needs you comes back
as `input-required` with the link.

It takes plain words, or an exact command in a `data` part. The commands are the
[MCP tools](../mcp_tools.md) you may use, with the same names and fields:

| Send | You get |
|---|---|
| `{"commands": true}` | every command you may run, and whether it waits |
| `{"commands": "source"}` | the ones about a word |
| `{"commands": "add_source"}` | what that one takes |
| `{"command": "add_source", "arguments": {"knowledge_base": "q3", "target": "https://example.com/docs"}}` | its result, as text and as `data` |
| `{"approval": "ap-…"}` | what became of something that waited |

Looking things up and changes you can undo run at once. Deleting, reaching other
people and spending wait for you, also where an Admin lets MCP tools delete at
once. The approval shows the command and every value, and it runs with your rights
when you press it. A key or password is never taken here: type it in the app.

## Over each door

| | API | MCP | A2A |
|---|---|---|---|
| Ask | `POST /agent/talk`, `POST /agent/runs` | `talk_to_agent` | your agent's address |
| What waits | `GET /approvals`, `GET /approvals/{id}` | `agent_session` `approvals`, `approval` | the link in the reply |
| Press | `POST /approvals/{id}`, signed in | by the link | by the link |
| Exact change | the route of each | the tool of each | `{"command": "…", "arguments": {…}}` |
| Held | `GET /held`, `POST /held/{id}/restore` | `agent_session` `held`, `bring_back` | the same, as a command, or say "undo" |

The MCP tools that delete keep their names and inputs and now answer
`waiting_for_approval` with a link where people sign in
(`agents.tools_delete_at_once` brings back the old way). Your own scripts with a
key delete as before unless `agents.keys_delete_at_once` is `false`.
