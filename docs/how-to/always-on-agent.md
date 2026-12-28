# The always-on agent

The agent looks at what changed and prepares work for one person at a time. It never changes or
sends anything by itself: each item waits in **Agent** and in **Watches → Ready for you** until
that person uses it. [Talk to the agent](talk-to-the-agent.md) says how to ask it things.

Preparing work is an extension, and it ships switched off. Without it, the Agent page still
answers questions, and scheduled tasks and findings work as they are set up.

## Switch it on

1. Build the image with the extension: `PHEASANT_BUILD_EXTENSIONS=always-on`.
2. Allow it in the configuration:

   ```yaml
   agents:
     enabled: true
   ```

3. An Admin opens **Agent → Settings** and starts one day of counting. It records what it would do
   and the most that could cost, and calls no model.
4. After that day, the Admin lets it run.
5. Each person turns it on for themselves: say *turn on* to the agent, or use **Watches**. Nobody gets prepared work without asking.

`agents.enabled` needs `observability.usage` and a price for the writing model. Without them it
makes no model calls.

## What it does today

| When | What happens |
|---|---|
| A page your draft cites changed | It rewrites up to 5 lines that no longer match and checks each against the new page |
| A finding waits for review, a gap is yours, a watched answer changed | One line in the digest |
| A page behind your saved answer changed | One line in the quiet log |

Each item says why it came to you and which pages it used. You can change the wording first. If
you edit the draft before you use the item, your edit wins and the item is closed.

At most 3 items a day are ready. The rest go to the digest. A kind you leave unused 5 times in a
row drops to the digest, and after 10 it stays quiet.

## Pause

**Pause agent** is on every Watches view and says what is still running. A paused agent starts no
job, and a running one stops before its next model call, save or send. Resuming is for the person.
An Admin can pause it for everyone.

## Does it help?

One item in ten is held back without anyone seeing it, never one with a deadline. **Agent → Settings**
compares how often people did that work themselves with how often they used what was shown.

## Limits

All of them are in **Agent → Settings** and under [`agents`](../configuration.md). See
[Agent safeguards](agent-safeguards.md).

Every job and every item you use or turn down is in the audit log (`GET /audit`), with the
agent's name and the person it was for.
