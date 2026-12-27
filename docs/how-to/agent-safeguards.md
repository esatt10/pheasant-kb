# Agent safeguards

These rules hold for any work pheasant starts by itself: the
[always-on agent](always-on-agent.md) and [scheduled tasks](scheduled-tasks.md). Both ship
switched off.

## Spending

Every paid call sets aside the most it could cost before it is sent, in one PostgreSQL
transaction that locks every limit it counts toward (`persistence/spend_book.py`). When
any limit has no room, the call is not made. The answer's real cost replaces the amount
set aside. A call whose outcome is unclear, because the connection dropped or the process
ended, counts as its most.

- This covers a person's questions too, so `models.monthly_spend_limit` holds when many
  calls start together, and when `observability.usage` is off.
- A person's question on a model with no stated price still runs and is reported as
  unpriced. Work that runs by itself makes no call without a price or without metering.
- Retries, embeddings, reranking, judgements and Exa searches draw on the same job's
  budget. Image captions, transcription and dictation are not metered, so work that runs
  by itself must not use them.

## Changes

Each indexed, changed or removed document writes one `change_events` row in the same
transaction as the change. A reader acknowledges each event by id, so two changes saved in
the opposite order to their times both arrive. A reader that fails waits 1 minute, then 5,
then sets that event aside and goes on.

A reader that keeps a cursor instead sees a change once every transaction that began before it
on the same PostgreSQL server has ended, so it never passes one that is still being saved. A
long transaction delays it; nothing is lost. After restoring a database backup, start such a
reader again without its cursor.

## Jobs

- One trigger, person and document version make one job, however often the event arrives.
- A claim carries an epoch. A worker that lost its job cannot spend, save or send.
- Pause is read from the database before each call, save and send. Work already in flight
  finishes, and its result is not used.
- An approval belongs to the version the person saw and works once. A send that a crash
  left unclear shows as *not sure* and is never sent again by itself.

## Switching on

`agents.enabled: true` allows it; the mode stays `off`. `counting` records what would run
and the most it could cost, with no model calls. After `trial_hours` a person with
`settings.manage` can set `running`.
