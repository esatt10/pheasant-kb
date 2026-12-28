# Scheduled tasks

Ask for something once, later or again, in your own words:

> Every Monday at 8, tell me what changed in the refund docs

pheasant shows how it understood you before it saves anything: the task, when, the next three
times, what it reads, what it may do and the most it can cost. **Try it now** runs it once as your
own question. **Change something** opens the same fields.

Ask in the chat or on the **Scheduled** page.

## Switch it on

```yaml
agents:
  schedules_enabled: true
```

The runner is part of the [always-on agent](always-on-agent.md) extension and uses the same
counting day, limits and Pause. The two switches are separate: you can allow tasks without the
agent.

## How a run works

- It runs as you, with the access you have at that moment. If you lost access, the task pauses.
- It starts from your ask, a [brief](agents-share-knowledge.md) and the last result.
- If the pages behind the answer did not change, it says so and calls no model.
- 8:00 stays 8:00 when the clocks change. A time that the change skips runs an hour later.
- After downtime it runs once, marked late.
- A run still going is never started twice.
- A failed run tries twice more. After 3 failures in a row the task pauses and says why.
- After 5 results you did not open, it asks once whether to keep it.

A task runs once an hour at most. One person can have 4 runs an hour and 15 tasks in all knowledge
bases together, counted under one lock (`agents.schedules_per_person`). A run that is over the hourly limit waits. At most 2 jobs run at once in an install
(`agents.max_running`), so many tasks set for the same minute start one after another.

## Posting

Add "and post it in #support". The channel must be [bound](../../extensions/workplace/README.md)
to this knowledge base in Slack, and your Slack account linked. Each result waits in **Ready for
you**, and is posted only when you press the button. A newer result replaces one you did not post.
If pheasant cannot tell whether a post arrived, it says so and does not send it again.

Teams channels are not offered yet.

## From an agent or a script

An agent can propose a task with `create_schedule`; it waits under **Needs you** until you save it.
A harness uses the same routes: `POST /schedules` returns the card, and the same call with the
card's `confirm` saves it. Send `agent` to propose instead.

## For extensions

- `ready_tasks`: tasks to offer on the Scheduled page. GTM offers two.
- `places`: where a result can be posted. `reachable(context, person)` lists them, `post` sends,
  and raises `PostRefused` only when nothing was sent.
