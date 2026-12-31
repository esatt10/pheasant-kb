# Scheduled tasks

Ask for something once, later or again, in your own words:

> Every Monday at 8, tell me what changed in the refund docs

pheasant shows how it understood you before it saves anything: the task, when, the next three
times, what it reads, what it may do and the most it can cost. **Try it now** runs it once as your
own question. **Change something** opens the same fields.

Ask on the **Scheduled** page, in the **Agent** window, or in Ask by starting with `@agent`.

## Switch it on

```yaml
agents:
  schedules_enabled: true
```

The runner is part of the [always-on agent](always-on-agent.md) extension and uses the same
counting day, limits and Pause. The two switches are separate: you can allow tasks without the
agent.

## Schedules that change things

Off until an Admin turns on `agents.schedules_act`. Then a schedule can also do up to 5 things:

> Every day at 8, pause syncing drafts

The words are read once, when you save. The card lists each step, and says which ones ask you
first. A run repeats exactly those steps and uses no AI model.

- A step you can undo is done, recorded with a receipt, and undone from the result.
- A step that sends something or spends money waits for your yes each time.
- A delete is never done alone. The schedule shows you one delete card a day at most
  (`agents.schedule_delete_hours`).
- If a step fails, the rest are not done, and the result says which.
- If a run is cut off inside a step, that step is not repeated. The result asks you to check it.

A [set of steps](action-sets.md) can be one of the steps: *Run Monday check every Monday at 8*. The
card lists what is in it. If the set changes later, the schedule stops and asks you to save it again.

"Sync the handbook every day" sets the source's own sync time. It is not a schedule and does not
count.

## When something happens

A schedule can wait for an event instead of a time:

> When a document is added to the handbook, tell me what it says

| Say | It starts when |
| --- | --- |
| a document is added, changed or removed | a sync saves it; changes close together start one run |
| a watched answer changes | a [watched question](conversations-and-visuals.md) has a new answer |
| sources disagree, a gap is found, a finding is proposed | the record is made |
| a sync fails, or works again | the first failure, and the first success after it |
| a schedule of yours finishes | it finishes; two deep at most |
| spending reaches the notice share, a knowledge base is about to expire | it is first seen |

"If nothing was added to the handbook by 9 every Monday, tell me" runs at 9 only when nothing was.

Waiting costs nothing: with no matching change there is no run and no model call. A schedule is
never started by its own changes.

## Limits

You can have 15 schedules, active and paused, across all your knowledge bases. Proposals and
finished one-time tasks do not count. A schedule ends after 90 days unless you **Renew** it.

## Workspace schedules

An Admin can save schedules for the whole workspace, up to 30, once `agents.workspace_schedules`
is on. They run as the **Workspace agent**, which has its own short list of rights.

1. Open **Scheduled**, then **Workspace**, and choose **I answer for it**. At least one signed-in
   Admin must.
2. Tick what it may do and in which knowledge bases. It starts with nothing. Private knowledge
   bases, access and settings that need an Admin cannot be ticked.
3. Save a schedule there, or say "for the workspace, every Monday at 8, ...".

It never borrows the rights of the Admin or the key that saved a schedule. A step it must ask for
goes to the Admins who answer for it. An API key with the Admin role can save a schedule, but it
cannot tick rights, raise a limit or approve.

When the Admin or the key that saved a schedule loses its rights, the others have 7 days to save
it again before it pauses. When no Admin answers any more, all of them pause.

## How a run works

- It runs as you, with the access you have at that moment. If you lost access, the task pauses.
- It starts from your ask, a [brief](agents-share-knowledge.md) and the last result.
- If the pages behind the answer did not change, it says so and calls no model.
- 8:00 stays 8:00 when the clocks change. A time that the change skips runs an hour later.
- After downtime it runs once, marked late.
- A run still going is never started twice. A change that arrives meanwhile starts one more after it.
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
