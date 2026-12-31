# Talk to the agent

Write in plain words. There are three ways to reach the agent:

- **The Agent window.** Press **Agent** at the top of any page, Ask included. It knows what you have
  open. See [the agent on every page](action-sets.md#the-agent-on-every-page).
- **`@agent` in Ask.** Start a message with `@agent` and that message goes to the agent instead of
  being answered: *@agent archive Q3 launch*.
- **The Agent page**, first in the sidebar.

**Ask answers right away.** A message there without `@agent` is a question for your sources and never
goes through the agent first, so nothing delays the answer. The one exception is your reply when the
agent has just asked you something (*Which one?*).

The Agent page and Ask differ in what they can reach.

| | **Agent** (`/agent`, and the Agent window) | **`@agent` in Ask** |
|---|---|---|
| Works in | Every knowledge base you can open | Only the knowledge base that is open |
| Questions | Answered from all of them; sources are grouped by knowledge base | Answered from the open one |
| Changes | Any of them, and creating, copying, archiving or removing one | The open one and its sources |
| Tasks, prepared work, findings | From all of them, each marked with its knowledge base | From the open one |
| Conversation | Its own, kept in this browser tab through a reload | Its own; a reload starts a new one |

Ask for something outside the open knowledge base in the chat and nothing happens. The chat says so
and gives you a link that carries your words to the Agent.

The Agent never guesses where to make a change. If a source is in one knowledge base it uses that
one; otherwise it asks *Which knowledge base?*. You can say it yourself: *In Q3 launch: sync
handbook*. A correction goes to the knowledge base the wrong answer came from.

| Say | You get |
|---|---|
| *What is in each of my knowledge bases?*, *Which sources failed to sync?*, *What could nobody answer this month?*, *Who can open Q3 launch?* | The answer itself. The agent [looks it up](#it-looks-for-itself) in the running app |
| Any question | The ordinary answer from your sources, with tables, code, math, diagrams, figures and the pages it used |
| *That's wrong, it is 500*, *Change the city of Acme to Indianapolis* | A card with what is wrong now and what is right. See [Corrections](corrections.md) |
| *Create a knowledge base called Q3 launch*, *Copy*, *Rename*, *Archive*, *Restore*, *Delete*, *Keep ... for 30 days*, *Describe ...* | A card with exactly what happens. Nothing changes until you confirm |
| *Make one knowledge base out of handbook and support*, *Remove launch-dev* | A card that makes or removes a [virtual knowledge base](knowledge-bases.md#composed-and-task-knowledge-bases). The ones it reads are never changed |
| *Add https://example.com to Q3 launch*, *Remove*, *Copy* or *Move* a source, *Sync*, *Pause*, *Sync ... every day* | The same, for sources, in the open knowledge base, or in any from the Agent |
| *Show my knowledge bases*, *Most used sources*, *How often is handbook used?* | The list, or the [usage](source-usage.md) |
| *Every weekday at 8, tell me what changed in the refund docs* | A card with what it understood, the next three runs and the cost. Nothing is saved until you press **Save** |
| *What's ready?*, *Catch me up* | Work prepared for you: the wording now and the new wording, or the exact post. Use it, change it first, or say it is not useful |
| *Show my tasks*, *Latest results* | Your scheduled tasks and what they found |
| *Findings* | What other agents learned, for a person to confirm |
| *Status*, *Limits*, *What did you leave out?* | What is running, what it may spend, and why something waited |
| *Pause*, *Resume*, *Turn on*, *Turn off* | Stops or starts work prepared for you |

These are examples, not commands. With a chat model connected, say it your own way: *We need
somewhere private for the Q3 launch with a copy of the handbook, just for a month*. A short, exact
phrase is read without a model. Without one, only phrases like those above work.

## It looks for itself

A question about the app is not a question for your documents. The agent looks in the running app
and answers from what it finds. It does not tell you where to look. It can look at:

- what each knowledge base holds and is about, its documents, and who can open it
- syncs, files with problems, and how much sources and documents are used
- questions nobody could answer, watched questions, saved reports and scheduled tasks
- passages in the documents, when the answer needs both

It can look again if the first look was not enough, up to three times and for at most 50 seconds.
It sees only what you can open, and in the chat only the open knowledge base. If you ask it to
look and then act (*sync whichever sources failed*), it looks first and then shows a card for each
change. Without a chat model, common questions such as those above show the facts as they are.

If the agent looks when you wanted your documents searched, press **Ask it as a question instead**.

## Changes

**Several things at once** become one card with every step on it. One press does the steps you can
undo; a step that costs money or reaches other people waits for a second press, and a delete always
has its own. Keep the steps under a name to run them again:
[Several steps and sets](action-sets.md).

**What is open** counts when you use the **Agent** button at the top of a page: *pause this* means the
source you have open.

**When something is missing** the chat asks, and you can answer in a word.

**Questions stay questions.** "How do I pause a deployment?" is answered from your sources. If the
chat takes a question for a request, press **Ask it as a question instead**. If it takes a request
for a question, start with `@agent`. In Ask only `@agent` reaches the agent, so say *@agent pause
handbook* there.

You can also take documents out and bring them back (*nobody needs the 2019 price list, take it
out*), and in a GTM catalog add a company, research one again or remove one (*look at Acme again*).

A card is checked again when you confirm it. If something changed since you saw it, nothing
happens and you get a new card. An agent can prepare a card but never confirm it. Deleting a
knowledge base waits out the grace period, and **Undo** restores it until then. A virtual knowledge base goes at once: only the selection is
deleted, with anything you saved or uploaded in it, and the card says how many files that is.

A name that is almost right is offered back (*Did you mean launch-dev?*). A name that is like
nothing you have is answered with your list, never with another knowledge base to remove.

Settings for work prepared for you are under **Scheduled**, *Work prepared for you*.

Nothing about a conversation is kept in the knowledge base. What you asked and what was done is in
your session, which you can read, export and undo from: [Agent sessions](agent-sessions.md).

## The same reply in each channel

One operation, `services/agent_talk.py`, returns a reply as typed parts. Each channel draws them in
its own way.

| Part | Web app | Slack | Teams | MCP |
|---|---|---|---|---|
| Text, answer | Full answer view | Markdown block: tables, code, links | Text, a real table, monospaced code | `parts` and `text` |
| Diagram | Drawn, can be redrawn | Table or list of its links | Table or list of its links | Diagram data and list |
| Prepared item | Before and after, edit in place | Before and after, buttons | Before and after, buttons | To read only |
| New task | Card you can change and save | Link to the card | Link to the card | To read only |
| Finding | Confirm, edit, reject, flag | **Confirm** button, reject by its code | **Confirm** button, reject by its code | To read only |
| Change to a knowledge base or source | Card you confirm | Buttons, in a direct message | Buttons, in a direct message | To read only |
| Delete | Card you confirm | Link to the page that names every item | Link to the page that names every item | Link to that page |
| Correction | Card you change and save | Not offered | Not offered | `correct_answer` proposes one |
| Status, limits | Tiles | Fields | Fact list | `parts` and `text` |

If Slack refuses a layout, the same words are sent as plain text.

- **Slack and Teams:** what the agent has for you is shown in a direct message only. In a channel it
  asks you to write to it directly.
- **Buttons are tied to what you saw.** A button for an item or a finding carries its version. If it
  changed since, nothing happens and you are told.
- **Slack setup:** turn on *Interactivity* in the Slack app and set its request URL to
  `https://<your address>/workplace/slack/actions`. Without it, everything works except buttons
  that act; the words behind them can be typed instead. Links need `PHEASANT_PUBLIC_URL`.
- **MCP:** `talk_to_agent` may look, propose and pause. It cannot use an item, resume the agent,
  turn it on or off, or save a task. Those are for the person.

## API

`POST /agent/talk` with `{"text": "What's ready?", "tz": "Europe/Oslo"}`. Leave `text` out for the
opening. The reply has `intent`, `parts`, `text` and `suggestions`. `intent` is `look` when the
agent looked something up in the app; that can take up to a minute. `"answer": false` hands a
question back as a `question` part, so a client can stream it from `/assistant/chat/stream`.

`scope` is `knowledge_base` (only the one the request names, or the configured one) or `workspace`
(every one the caller can open). Left out, a request that names a knowledge base stays in it and one
that names none covers all. With `workspace`, parts carry `knowledge_base` and
`knowledge_base_name`; send the first back to `POST /agent/actions` with the same `scope`. An action
outside the scope is `409 OUTSIDE_KNOWLEDGE_BASE`.

`recent` (`said`, `replied`, `asked`) is the last few turns, so a short reply makes sense.
`previous` (`question`, `answer`, `answer_id`, `documents`) is the last answer, so "that's wrong"
has something to correct. An `action` part carries an `action`, a `code` and, for several steps,
`then`; send them back to `POST /agent/actions` to do it. `parts` in the reply is the next card.
The reply names its `session`: send it as `conversation_id`
with the action (`422 SESSION_NEEDED` without it). `everything: true` does every step that needs no
second press. A card with several steps also has a `list`: follow, press, stop and undo it at
`/agent/lists/{list}`. `409 ACTION_CHANGED` means it changed since: ask again.

`done` parts report a change that was made at once. One call covers questions and requests, so an integration does not need to tell them apart: a
person's app uses `POST /agent/talk`, an agent uses MCP `talk_to_agent` (it gets cards without a
code). An extension adds operations through `Extension.chat_actions`, each with its level, the right it
needs, how it is undone and an example. All of them are listed under [Agent actions](agent-actions.md).
