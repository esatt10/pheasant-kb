# Talk to the agent

Open **Agent**, write in plain words, and act on what comes back without leaving the
conversation.

| Say | You get |
|---|---|
| Any question | The ordinary answer from your sources, with tables, code, math, diagrams, figures and the pages it used |
| *Every weekday at 8, tell me what changed in the refund docs* | A card with what it understood, the next three runs and the cost. Nothing is saved until you press **Save** |
| *What's ready?*, *Catch me up* | Work prepared for you: the wording now and the new wording, or the exact post. Use it, change it first, or say it is not useful |
| *Show my tasks*, *Latest results* | Your scheduled tasks and what they found |
| *Findings* | What other agents learned, for a person to confirm |
| *Status*, *Limits*, *What did you leave out?* | What is running, what it may spend, and why something waited |
| *Pause*, *Resume*, *Turn on*, *Turn off* | Stops or starts work prepared for you |

Only a whole phrase counts as one of these. "How do I pause a deployment?" is a question. Reading
your words uses no AI model; only a question does.

The conversation stays in this browser tab. A reload starts a new one, and nothing about it is kept
in the knowledge base.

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
opening. The reply has `intent`, `parts`, `text` and `suggestions`. `"answer": false` hands a
question back as a `question` part, so a client can stream it from `/assistant/chat/stream`.
