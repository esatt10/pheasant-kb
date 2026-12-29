# Let agents share what they learn

Every agent that connects to a knowledge base can start with what is already known and leave
what it learned for the next one. Nothing here runs by itself, and no model writes a brief.

## Connect the small address

`/mcp/work` serves nine tools (`get_brief`, `search_context`, `ask_knowledge_base`,
`read_document`, `leave_findings`, `flag_finding`, `open_job`, `claim_work`, `list_changes`) in
under 16 KB. The Connect dialog lists it as `work`. `/mcp` still serves everything.

Every tool on every address says whether it only reads (`readOnlyHint`).

## The brief

`get_brief` (`POST /briefs`) takes a task and returns, in about 1,500 tokens:

- findings a person confirmed, and dead ends
- answers someone verified
- pages that disagree
- pages that changed, if you pass `since`
- what an extension adds, such as searches your agents already made
- where to look first

It holds only what the caller may open. When nothing fits, it is empty and says why. See the
one your agent would get under **Artifacts → What agents are told**.

```bash
pheasant brief "Fix the invoice rounding"
pheasant brief --diff              # findings and decisions on the files you changed
```

`--diff` matches file names from the end of the path, so a finding on `README.md` at the root
of a source shows for any changed `README.md`.

### Claude Code

The plugin (`docs/how-to/agent-research-plugin.md`) asks for a brief when a session or a helper
agent starts. The task is the folder name, the branch and the last commit's subject; your
prompt is not sent. If the region does not answer in 2 seconds, work starts without one. Put
`brief: off` in the repository's `.pheasant-kb` file to stop it.

### Other agents over A2A

A published knowledge base also offers these skills. Send `metadata.skillId`:

- `brief`: the pages to read first, from the index only
- `propose-finding`: leave a finding, with `metadata.evidence` as `[{source, path}]`
- `wiki`: read the [wiki](living-wiki.md), listed while it has pages, with `metadata.page` or
  `metadata.query`

An outside agent can propose. It cannot confirm.

## Findings

`leave_findings` keeps up to 20 at a time. Each cites a page the writer can open.

| State | Meaning |
|---|---|
| Proposed | Waiting for a person. Only its writer's agents see it |
| Shared | Confirmed. In briefs for everyone who can open every page it cites |
| Needs a look | Someone flagged it, or a page it cites changed |
| Expired | Not used in a brief for 28 days (`agents.finding_unused_days`) |
| Rejected | With the reason, which the agent reads if it tries again |

A person decides under **Artifacts → Findings**, or in Slack or Teams by writing `findings`
and then `confirm <code>` or `reject <code> <why>`. A decision counts for the version that was
read: if the finding changed, it is refused.

Confirming writes an ordinary artifact record that cites the same pages.

**An org record with no evidence also starts Proposed**, and so does any org record an agent
writes. When a region has more than one knowledge base, a record must name one.

A ranking rule (`alias`, `preference`, `exclusion`) for a person or a session changes ranking
only for them.

## Several agents on one job

`open_job` with the same task joins the job that is already open. `claim_work` hands out the
next part, and no two agents get the same one. A claim lasts 15 minutes
(`agents.claim_minutes`) unless it is extended, and an agent that lost its claim cannot finish
the part. Findings left with the job's id reach the others on that job at once. A job ends
when it is closed, or after a day without use (`agents.space_idle_hours`). See them under
**Activity**.

## Follow what changed

`list_changes` (`GET /changes`) returns what changed since `cursor`: documents, findings, watched
answers, drafts, gaps, conflicts and scheduled results. Keep the `next` value for the following
call. An MCP client that supports subscriptions can subscribe to `pheasant://findings/{id}` and
`pheasant://briefs/{id}` instead.

## What relies on a page

A document shows **Used by**: the drafts, watched questions, saved answers, findings and agent
briefs that cite it, and which of them read an older version. Agents call `who_relies_on`. Items
you cannot open are counted, not named.

## For extensions

`Extension.brief(context, request)` yields items with `section`, `id`, `text`, and optionally
`why` and `cites`. At most five are used, and an extension that fails is left out.
