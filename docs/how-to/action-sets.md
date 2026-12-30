# Several steps, sets of steps and the agent on every page

Ask for several things at once and you get one card with every step. Keep the steps under a name and
run them again with one press. The **Agent** button at the top of every page opens a small window
that knows what you have open.

## One card for several steps

> Pause handbook, read support again and build the wiki

The card lists each step, what it changes and whether it can be undone. The button says how many
steps it covers: **Do 2 steps**.

- **Steps that cost money or reach other people** wait for a second press, after the first ones. An
  Admin can turn that off (`agents.second_press`), and then one press covers them too.
- **Deletes** always have a press of their own, and you must be signed in.
- **What does not depend on each other** runs side by side, three at a time. A step that needs an
  earlier one waits for it.
- **When a step fails**, the ones after it do not run, unless you said to go on. You can go on from
  the first step not done, try one again or leave one out.
- **Stop** takes effect before the next step. **Undo** goes backwards through what can be undone.
- **If the server stops halfway**, the list goes on by itself. A step that may have run is not
  repeated: the card says so and asks you.

A card holds up to 10 steps. A step can cover up to 25 things, and a card shows at most 100 rows. If
anything a step names has changed since you saw the card, that step is refused and nothing in it is
done.

## The agent on every page

Press **Agent** at the top of any page. The window names what it sees, such as *handbook* or the
three rows you ticked, and *this* and *these* mean exactly that. Press × on a name to leave it out.
The buttons under it fit what is open: pressing one shows its card with no AI model in between.

- It gets the names and ids of what is open, never the page's contents, in 2 KB at most.
- It has your rights. Something you may not open is not sent and not named.
- The conversation is the one in the **Agent** tab. **Open in Agent** takes you there.
- Escape closes it. On a phone it is a sheet from the bottom.

A question asked there is answered from what is open first. **Ask the whole knowledge base** looks
wider.

## Keep steps as a set

After steps ran, press **Save as a set** and name them, or say *Save that as Monday check*. What was
open becomes a blank, so the set works on another item: a set made with *Acme* open asks for *the
open company*.

Run one by saying *Run Monday check*, from the window on a page it fits, or from **Agent > Sets**.
Running a set uses no AI model to plan. It shows the same card and needs the same presses as the
steps would without it.

**Agent > Sets** lists yours, those shared with you and the ready ones. There you can change the
steps and their order, see earlier versions, share a set and put it away. A set that names an action
that is gone says so and does not run.

| Ready set | Does |
|---|---|
| **Read again whatever failed** | Reads every source whose last read failed |
| **Settle held changes** | Publishes the wiki pages that wait for a decision, each one on the card |
| **Refresh an account** (GTM) | Researches the open company again, briefs you and watches its leadership |

**Sharing.** A set is yours alone until you share it with a knowledge base (this needs
`artifacts.manage`). Everyone who can open it can then run the set, each with their own rights: a
step they may not do is marked, and refused. A person can have 100 sets.

**On a schedule.** *Run Read again whatever failed every day at 7*. If the set
changes later, the schedule does not run the new steps by itself: it says so, and you save it again.
A set counts as one of a schedule's steps, and what asks for your yes still asks each time. See
[Scheduled tasks](scheduled-tasks.md).

## The same from everywhere

| | See and change | Run | Follow, stop, go on, undo |
|---|---|---|---|
| App | **Agent > Sets** | the window, or *Run ...* | the card |
| API | `GET`, `POST /agent/sets`, `PUT /agent/sets/{id}` | `POST /agent/sets/{id}/run` | `GET`, `POST /agent/lists/{list}` |
| MCP | `action_sets` with `action`: `list`, `read`, `save`, `edit`, `share` | `action: "run"`, then again with `run` to follow | the link it returns |
| A2A, your agent's address | *My sets*, or the command `action_sets` | *Run ...*, the command, or the set as a skill on its card | *stop*, *undo* |
| Command line | `pheasant sets list`, `show`, `save`, `edit`, `share` | `pheasant sets run NAME --company acme` | `pheasant sets follow`, `stop`, `go-on`, `undo` |

No door gives more than another. An agent, a key or a script can get a card ready and never press a
step that deletes, spends or reaches people: it gets the link, and a signed-in person presses.

```bash
pheasant sets run refresh-account --page gtm/company/acme
pheasant sets run "Monday check" --yes     # presses what you can undo; the rest waits for you
```

```bash
curl -X POST "$PHEASANT_URL/agent/talk" -H "Authorization: Bearer $PHEASANT_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text": "pause this", "page": {"tab": "sources", "knowledge_base": "q3-launch",
       "open": [{"kind": "source", "id": "handbook"}]}}'
```

Send `steps` (each `do` and its fields) or `set` instead of plain words and nothing is read by a
model. `404 PAGE_ITEM_NOT_FOUND` means that the page named something that is gone or that you cannot
open; the reply is the same for both.

## Two faster ways, off by default

An Admin can switch these on under **Admin**, *Approvals*:

- **The open tab's actions first** (`agents.tab_actions_first`): a request is read against the
  actions of the open tab, and against all of them only when none fits.
- **Show the first step early** (`agents.first_step_early`): each step appears in words while the
  rest is still planned. Nothing can be pressed until the card is whole. Planning starts before the
  agent knows that you asked for a change, so some plans are paid for and not used. Over HTTP this is
  `POST /agent/talk/stream`.

Score both with your own model before you switch them on. This reads 120 test requests, 40 of them
with several steps, and changes nothing:

```bash
pheasant eval bench requests --config pheasant.yaml
```

## How long it takes

Every request keeps how long each part took, in milliseconds: `judge` (is this a request?), `plan`,
`look`, `names` (finding what the steps name), `card` and `total`. Every list keeps when it was shown,
pressed and first done. This reads both, for the last seven days:

```sql
SELECT part.key AS part, count(*) AS n,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY part.value::numeric) AS p50_ms,
  percentile_cont(0.95) WITHIN GROUP (ORDER BY part.value::numeric) AS p95_ms
FROM agent_steps, jsonb_each_text(result_json::jsonb->'took') AS part
WHERE kind = 'ask' AND started_at::timestamptz > now() - interval '7 days'
GROUP BY 1 ORDER BY 3 DESC;

SELECT count(*) AS n,
  percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM
    first_done_at::timestamptz - pressed_at::timestamptz) * 1000) AS press_p50_ms
FROM agent_lists WHERE first_done_at IS NOT NULL
  AND created_at::timestamptz > now() - interval '7 days';
```
