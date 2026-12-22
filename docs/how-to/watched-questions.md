# Watched questions

A watched question is a question the region keeps asking for you. After each
sync of the sources its answer drew on, the region looks up its evidence again.
When a document behind the answer changed, it asks the question again, and a
new answer becomes a new version that you see as unread. When nothing it rests
on changed, no model is called.

You can also watch any saved artifact (a report, a composed result, a saved
thread). Those are not re-asked, but nobody watching one loses it quietly: a
watcher is told before it is deleted, archived or retired.

## Watching

| Where | How |
|---|---|
| Chat | `@watch how long do refunds take` answers and watches; `@watch` alone watches the previous question. The **Watch this question** button under an answer does the same. |
| Artifacts panel | **Watch** / **Unwatch** in an artifact's header. |
| HTTP | `POST /watches` with `question`, `artifact_id` or `answer_id`; `POST /artifacts/{id}/watch`. |
| MCP | `watch_question`. |

A question is kept as an artifact of kind `question`, in the `artifacts`
source like every other artifact, so it is searched, browsed and walked in the
graph. Two people watching the same words (case and spacing aside) share one
artifact and each has their own watch. The watch id is the artifact id.

Watching an answer you already have (the chat's button, `answer_id`, `@watch`)
keeps that answer as version 1. It is not asked a second time.

## What happens after a sync

The re-check reads the region's change feed (`sync/change_feed.py`): the
`sync_events` rows written since it last looked. For each watched question
whose sources one of those syncs touched:

1. Its evidence is looked up with the ordinary search, as the question's owner,
   so access rules hold exactly as in chat.
2. The documents and chunks returned, with each document's sha256, are reduced
   to a fingerprint. If it matches the last one, the check ends there. A search that ran out of time is not a change: it is read again on the next pass.
3. Otherwise the question is asked again on usage channel `watches`. The same
   answer text records nothing new. A different answer becomes the next
   version, with a change row holding the answer before and after and which
   documents were added, modified or removed.

`artifacts.watch_reanswers_per_pass` (8) caps how many questions are asked
again in one pass; the rest are asked on the next. `watch_recheck_seconds`
(15) is how often the region looks, and `0` turns the re-check off. Only one
process re-checks at a time (the `__watches__` lease), so a fleet re-asks each
question once.

## Reading changes and notices

The **Watches** page (under More, with an unread count on its link) lists your
watches with unread changes first. Open a watch to read each version's before
and after; **Mark seen** clears its count. **Pause** stops re-checking without
ending the watch.

Notices say what was removed or paused under your watches: the question and
its last answer (copied, so the notice outlives the artifact), why, and who did
it. The person who removed something is not notified of their own act.

| Reason | Effect on the watch |
|---|---|
| `archived`, `archived_retention` | Paused; resumes with a `restored` notice when the artifact is restored. |
| `access_lost` | Paused for that person only; resumes if access comes back. |
| `deleted`, `deleted_bulk`, `folder_removed`, `thread_deleted`, `output_retired`, … | Ended; the notice keeps the last answer. |

Over HTTP these are `GET /watches`, `GET /watches/{id}/changes`,
`GET /watches/notices` and `POST /watches/notices/read`; over MCP
`list_watches`, `list_watch_changes`, `list_watch_notices` and
`mark_watch_notices_read`.

## Stopping

`@unwatch` (the previous question), `@unwatch refunds` (by its words),
`@unwatch all`, the Watches page's **Unwatch**, `DELETE /watches/{id}` or MCP
`unwatch`. Only your watch ends: the question, its versions and anyone else's
watch stay. Unwatching twice is not an error.

## Turning it off

`artifacts.watches_enabled: false` refuses new watches. Notices already written
stay readable.
