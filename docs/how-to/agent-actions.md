# What the agent can do, and how a feature joins it

The agent can do what you can do in the app, with your rights and nothing more. `GET /agent/actions`
lists every action with its level, right, undo, cost and an example to say. MCP has the same list:
`agent_session` with `action: "actions"`.

## Levels

| Level | Means | When you ask for it | In a scheduled task |
|---|---|---|---|
| 1 | Looks something up | Answered at once | Allowed |
| 2 | Prepares something for you | Done | Allowed |
| 3 | Changes something you can undo | A card. Done at once if you chose that | Only if the task's card lists it |
| 4 | Reaches other people, or can cost money | A card, always | Asks you each time |
| 5 | Deletes | An approval or a card with the exact items. Documents, sources and saved work are held for 14 days; the card says when something cannot be brought back | Asks at most once a day |

An action's right is the one its button needs. It is checked again when the card is pressed. A
person of one company can't use an action that changes something all companies share.

## What stays with you

Some things have no action, and the reason is written next to each: typing a password or key,
approving, signing in, and moving files between your computer and pheasant. They are listed in
`services/agent_parity.py`, and an extension lists its own in `person_only`.

## Rules for a new feature

1. A feature is an action first. Its button, route and tool call the same function in `services/`.
2. Every action states its right, level, undo, cost and one example ask.
3. "Stays with the person" needs a written reason.
4. A delete has a preview of the exact items and a hold, or says why not.
5. The app has no private abilities. A test compares every address the web app calls with the list.
6. Each action is tested in words: asked for, pressed, and refused without the right. Where it can
   be undone, that is tested too.
7. Extensions follow the same rules. An extension with an undeclared change stops the start.
8. Every action says if it can be scheduled.
9. Every setting is on the one list, with its sentence and page.
10. A tab names what is open on it. The page registers each item with `useOpenItem` or `PickItem`, and
    the server knows its kind in `services/page_tabs.py` (an extension: `Extension.page_tabs`).
11. Every change leaves a record: who, the words, the right, the approval and the result.

| Test | Fails when |
|---|---|
| `tests/test_agent_parity.py` | a route, tool or web app call has no action and no reason; an action asks for less than its route; a named route is gone |
| `tests/test_agent_actions.py` | an action has no test, does not run from its own example, leaves an incomplete record, or runs without its right |
| `tests/test_admin_settings.py` | a setting is not on the list, or a page has more than 15 |

An action also becomes a step that people can keep in a [set](action-sets.md), with nothing more to write.

A short guide for coding agents is `.agents/skills/pheasant-add-action/SKILL.md`.

## What it costs

`GET /agent/costs?by=day` (`week`, `month`) gives your cost, sessions and changes for each period.
An Admin adds `everyone=true` for other people. Work in someone else's private knowledge base is
not in that total, and the answer says so. In the app it is **Sessions**, *What it cost*. To the
agent, say *What did the agent cost this week?*
