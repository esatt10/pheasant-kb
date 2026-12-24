# Serve a knowledge base: let someone else ask it

Serving lets another company, or one colleague, ask a knowledge base questions
and get short passages back. Nothing is copied to them and you can end it at
any time. To hand over a copy instead, [send a pack](knowledge-packs.md).

Today both sides must be workspaces of the same region.

## Let another company ask

1. On the Workspace page, choose **Serve** on the knowledge base. Pick the
   sources, the limits and, if you want one, an end date.
2. **Create invitation** shows an invitation once. Send it to an Admin at the
   other company. It works once, for 7 days, and opens nothing by itself.
3. They paste it under **Open a pack or invitation** and accept.
4. You see their company and verified tenant, and press **Confirm this
   company**. Only then can they ask.

An agent can prepare all of this. A signed-in person has to confirm, and has to
approve any later change that opens more.

To let one colleague ask a knowledge base they cannot open, enter their sign-in
address. There is no invitation: it appears in their list, and the audit trail
shows their own name.

## What may be served

- Files, uploads, public pages, repositories, and whatever a connection has
  indexed. Answers come from the index: a served question never reaches a live
  source, a connector or a credential.
- Never: private knowledge bases, folders and documents, documents shared with
  named people only, anything the content guard holds, live sources, and a
  knowledge base served to you. Masked text stays masked.
- A pack from someone else, only if its terms allow passing it on.
- A source you add later stays out until you add it to the grant.

## What they get

Up to 8 passages of 500 characters a question, each with its title, heading and
the day it was indexed. They never get file names, folders, source names,
settings, access lists or whole documents, and nothing says that something was
withheld. With **Answers only**, your model writes a short answer, you pay for
it, and no passage leaves.

They can describe the knowledge base, search it, ask it, and open a cited
passage. Everything else is refused.

## Limits

| Limit | Default |
|---|---|
| Questions | 60 a minute |
| Different passages | 10% of the knowledge base in 30 days, never under 200 |

Limits count per company and per knowledge base, across every replica and every
composition that includes it. At 80% the grant says so and the audit trail
records it. Past the limit they are told when it resets; you can raise it.

## On the asking side

The served knowledge base appears in the switcher and is asked like any other.

- Only the person's own question leaves, with secrets removed first. Nothing
  found in another knowledge base is ever part of it.
- A search of the whole workspace includes it only when you turn that on under
  **Settings**.
- When it does not answer within 2.5 seconds, the answer goes on without it and
  says so. After three failures it is skipped for 30 seconds. `origins` on
  every search and answer lists who answered.
- An answer that quotes it can be saved, drafted and exported. It keeps the
  quoted words, who served them and when they were read. See
  [What a saved quote still proves](#what-a-saved-quote-still-proves).
- Its passages cannot be packed or served on. An answer that also asked a served knowledge base does not use the web or live sources.
- It can be a part of a composed knowledge base, whole only.

## What a saved quote still proves

A saved answer or draft is a record of one moment. Each quoted passage is
checked with the serving side when it is saved, again when it is opened after
15 minutes, and whenever you press **Check again** (`recheck=true` on
`GET /artifacts/{id}` and `get_artifact`).

| `validity.state` | Meaning |
|---|---|
| `confirmed` | Still served exactly as quoted, on the date shown |
| `changed` | The passage was changed or removed. Statements citing it are marked **no longer provable** |
| `unavailable` | It could not be checked: ended, paused, over a limit or not answering. The last confirmed date stays |
| `read_once` | The serving side gives written answers only, so it stands for the date it was read |

A passage that only moved inside its document stays confirmed. If the same
words are served again, the statement is confirmed again. What was served to
one person is kept private to that person. The quoted words stay with the
company that saved them after access ends, so serve only what may be quoted.

## Serve a composed knowledge base

It is served as one knowledge base. Every file is checked against its own
part's setting, and a part owned by someone else waits for that person, who
answers under **Waiting for your yes**. The other side never sees the names of
your parts, only a label if you gave one, and is never told that a part is
missing. When a part's owner withdraws, it is gone from answers within 15
seconds and the rest carries on.

## End it

**End** stops the next question. If the owner's account is disabled, the grant
pauses until someone who manages the knowledge base takes it over. Removing a
knowledge base that others ask needs an extra yes.

## What is recorded

Each question writes one line on both sides with the same id: the grant, the
outcome, and how many passages and bytes crossed. The serving side sees a
stand-in for the person, different for every company. The words are stored as a
hash unless both sides agree to keep them.

## Refusals

| Code | Meaning | Next step |
|---|---|---|
| `GRANT_WAITING` | Accepted, not confirmed yet | The serving side confirms |
| `GRANT_PAUSED` | Its owner left, or it is archived | Someone there takes it over |
| `GRANT_ENDED` | Ended, or past its end date | Ask for a new invitation |
| `INVITATION_CLOSED` | Used, expired or withdrawn | Ask for a new invitation |
| `PERSON_REQUIRED` | An agent or key cannot do this | A signed-in person does it |
| `SERVED_LIMIT` | A limit is reached; the message says when it resets | Wait, or ask them to raise it |
| `SERVED_QUERY_ONLY` | It can only be asked | Search or ask it |
| `SERVED_NOT_KEEPABLE` | Its text cannot be packed or served on, or can only be kept privately | Ask for a pack |
| `SERVED_UNREACHABLE` | It did not answer in time | Nothing: it is tried again |
| `CITATION_GONE` | The passage is no longer served | Ask again |
| `ORIGIN_NOT_SHAREABLE` | It is private | Its owner shares it first |
| `ORIGIN_NO_FILES` | A composition picked a folder of a served part | Add it whole |
