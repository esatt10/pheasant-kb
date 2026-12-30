---
name: pheasant-add-action
description: Give a new Pheasant feature an agent action. Use when changing Pheasant's own code in a way that adds or changes a route, an MCP tool, an extension or a setting that alters something, or when tests/test_agent_parity.py fails.
---

# Add an action for a new feature

pheasant's agent can do what a person can do in the app. The build fails when a new change has no
action, so write the action with the feature.

1. **Put the work in one function in `src/pheasant/services/`.** The route, the MCP tool and the
   action all call it.
2. **Declare the action.** Add an `act(...)` to the `ACTIONS` of the closest
   `src/pheasant/services/agent_*.py`. An extension adds a `ChatAction` to its own `chat_actions`.
   `covers` names every route (`"POST /notes"`) and tool it stands for.
3. **State all of it:** `right` (the same as its route), `level`, `undo`, `example`, `area`, `cost`
   when it can cost money, and `schedulable=False` when it must not run by itself.

   | Level | Means | When a person asks |
   |---|---|---|
   | 1 | Looks | Done |
   | 2 | Prepares | Done |
   | 3 | Changes, easy to undo | Card, or done at once if they chose that |
   | 4 | Reaches other people, or costs money | Card, always |
   | 5 | Deletes | Approval of a fixed list, by a signed-in person |

4. **Give it an undo** with `returns` when the old state can be put back. Read what was there
   before the change, not after.
5. **A delete goes through `services/deleting.py`,** which shows exact items and holds them for
   14 days. If it cannot, say so in `undo` and `warn`.
6. **Test it in words.** Add a row to `REAL` in `tests/test_agent_actions.py`, or to `WIRED` when it
   needs something outside. The example sentence is what the test says, so start it with a verb.
7. **A setting** is one `Item` in `services/setting_catalog.py`. `settings.change` covers it then.

8. **A page with rows or something open** tells the agent about them: `PickItem` in a row,
   `useOpenItem` for what is open, `itemMark` on the element, and a `PageKind` in
   `services/page_tabs.py` (an extension: `page_tabs`) that finds the item with the caller's rights
   and names what can be done with it.

Some things stay with the person, such as passwords, keys and approvals. For those, add the route
with its reason to `STAYS` in `services/agent_parity.py`, or to `person_only` in an extension.

Check it with:

```bash
pytest -q tests/test_agent_parity.py tests/test_agent_actions.py
```

The rules behind this are in `docs/how-to/agent-actions.md`.
