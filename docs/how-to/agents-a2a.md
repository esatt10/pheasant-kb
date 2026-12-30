# Agents: let other agents ask, and ask them

[A2A](https://a2a-protocol.org) is an open protocol one agent uses to ask
another. A knowledge base can take both parts:

- **Published**, it answers other agents' questions with cited passages.
- As a **live source**, another agent is asked at question time and cited.

Both are on **Admin → Agents → Agents over A2A**, over HTTP (`/agents*`) and in MCP (`agents`).

## Publish a knowledge base

Publishing is off until the knowledge base's owner (or an Admin) turns it on.

- **UI:** Admin → Agents → Agents over A2A → **Publish**.
- **MCP:** `agents(knowledge_base="notes", action="publish")`.
- **HTTP:** `PUT /agents/publication` with an optional `name`, `description`,
  `tags` and `examples`.

A private knowledge base cannot be published, and one that is made private is
withdrawn at once. **Unpublish** ends it: every address answers "not found".

| Address | What it is |
|---|---|
| `/a2a/<knowledge base>/.well-known/agent-card.json` | Its card |
| `/a2a/<knowledge base>` | JSON-RPC (and HTTP+JSON for A2A 0.3) |
| `/a2a/<knowledge base>/v1` | HTTP+JSON for A2A 1.0 |
| `/a2a/workspace`, `/.well-known/agent-card.json` | One agent for every published knowledge base the caller may open, each a skill |

The card is public only when everyone in the region may open the knowledge
base. For any other, a caller without access gets the same "not found" as for a
name that does not exist. Set `server.a2a.public_url` when the region is reached
at another address than the request shows.

**Connect agent → A2A** shows the addresses and how the caller signs in: an
OAuth 2.0 token or a personal key, as `Authorization: Bearer`. The agent then
sees what that person may see and no more.

## What a caller gets

A finished task holds the answer's text, then one data part per cited passage:

```json
{"index": 1, "title": "Launch", "source": "notes", "locator": {"path": "launch.md"},
 "synced_at": "2026-12-25T09:00:00Z", "knowledge_base": "notes"}
```

They are the citations the Ask pane shows for the same question.

| Task state | When |
|---|---|
| `SUBMITTED`, `WORKING` | Accepted, then one update per step |
| `INPUT_REQUIRED` | The question is empty or names several documents; reply with the `taskId` |
| `COMPLETED` | The answer and its citations |
| `REJECTED` | Outside what this caller may ask, or refused by a rule |
| `CANCELED` | The caller canceled; the search and the model calls stop |
| `FAILED` | It could not be answered |

- **Versions.** 1.0 is spoken when `A2A-Version: 1.0` is sent. No header is
  answered as 0.3.
- **Conversations.** A `contextId` carries the caller's own earlier questions.
- **Index only.** A question to a published knowledge base never reaches a live
  source, the web or a connector, and cannot run a command or change anything.
  Your own agent's address can: see
  [An address for your own agent](agent-approvals.md#an-address-for-your-own-agent).
- **Replays.** A `messageId` runs once per caller; sending it again is refused
  (409). Tasks and events carry a nonce.
- **Webhooks** (push notifications) must be public `https` addresses. Private,
  loopback and metadata ranges are refused when the webhook is set and again,
  against the address actually connected to, on every delivery.
- **Signed cards.** Put a P-256 or RSA private key (PEM) in
  `PHEASANT_A2A_SIGNING_KEY`; the public key is at `/.well-known/a2a-jwks.json`.

Tasks run in the API process. Each is a row with its caller, state, tokens and
cost, shown under **Tasks from other agents** and counted in Usage under the
surface `a2a`, against the workspace that owns the knowledge base.

## Ask another agent

Give the agent's address or its card's.

- **UI:** Admin → Agents → Agents over A2A → **Add agent**.
- **MCP:** `agents(knowledge_base="notes", action="add", name="atlas", address="https://atlas.example.com")`.
- **HTTP:** `POST /agents` with `name`, `address`, optional `mode`,
  `connection`, `key`.

It becomes a [live source](live-sources.md) with adapter `a2a`: `@atlas …`
asks it alone, and the three modes work as for any other. A kept reply is a
dated document that names the agent and holds the question it answered.

It is asked once per answer, with the question as you wrote it. A plain search
waits only as long as `search.live.timeout_seconds`; an answer, or a question
that starts with its key, waits up to 30 seconds. The same question from the
same person within 10 minutes reuses the reply, and so does a sync that
refreshes kept ones.

### Its card is checked first

A card is text a stranger wrote, so none of it reaches a model that answers you
until it has passed:

1. Rules: size, schema, hidden or mixed characters, addresses on another host,
   text that instructs its reader, and skills that do not match the
   description.
2. A separate model call that sees only the card and has no tools.

A card that fails either is **held for review**. The agent is not asked, and
what it says about itself is not shown to a model. The Agents page lists what
was found; approve it or keep it held. Cards are read again every six hours,
and one that changes is checked again. With no model connected only the rules
run, and the card says it was not judged.

### Your question is checked too

The content guard reads every question before it leaves. One that holds a
secret or anything else the guard would mask is shown to you and not sent.

### When the agent asks back

| Surface | What you see |
|---|---|
| Chat | The question under the answer, with a reply box |
| MCP | An elicitation, where the client supports it; otherwise `live.questions` in the result |
| HTTP | 409 `AGENT_INPUT_REQUIRED` or 424 `AGENT_AUTH_REQUIRED` from `/agents/{name}/ask`; `live.questions` in an answer |

Reply with `POST /agents/questions/{id}` or `agents(action="reply")`. When an
agent needs you to sign in, sign in with it and say so; never send it a
password.

## Settings

`server.a2a` in [Configuration](../configuration.md#a2a-options-servera2a).
`enabled: false` turns the served half off for the whole region.

`scripts/benchmark_a2a.py` measures what A2A adds to an answer and how a region
holds up with many tasks at once.
