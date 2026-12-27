# The pheasant-kb research plugin for Claude Code and Cowork

The `pheasant-kb` plugin connects Claude Code (and Cowork) to your region. It
gives the agent the region's MCP tools, four skills, and a research log: every
web search and fetch the agent makes is recorded in your own log on your
region. Nobody else can read it, Admins included.

The plugin's source is `extensions/capture/plugin/pheasant-kb`. It is a
marketplace plugin, so it is installed with Claude Code's plugin commands from
a checkout of this repository.

## Install

```bash
claude plugin marketplace add ./
claude plugin install pheasant-kb@pheasant
```

Run them from the root of the checkout, where `.claude-plugin/marketplace.json`
is. Claude Code asks for two settings at install time:

- **Region URL**: your region, for example `https://kb.example.com`, with no
  trailing `/mcp`.
- **Personal key** (optional, sensitive): a key from your region's Access page,
  for runs with no browser to sign in. Leave it empty to sign in with your
  organization.

## What it adds

`.mcp.json` points the agent at `<region>/mcp/work`, nine tools instead of all of them. To
add documents or compose files from the same agent, also connect `<region>/mcp/agent`. The
plugin's hooks and scripts brief each session and keep the research log:

| Part | What it does |
|---|---|
| `hooks/hooks.json` `PostToolUse` | After a web search, a web fetch, or a search-like MCP tool, reports it to `log_agent_search` (up to 5 seconds, so it cannot hold the agent) and to the local spool |
| `hooks/hooks.json` `SessionStart`, `SubagentStart` | Asks for a [brief](agents-share-knowledge.md) and gives up after 2 seconds. It needs the personal key |
| `hooks/hooks.json` `UserPromptSubmit` | Records the prompt as a session event (asynchronously) |
| `scripts/log-event` | POSIX `sh`, so it runs in Claude Code's Git Bash on Windows; `headers` prints the bearer header for the MCP connection, and `event`/`prompt` post or spool a row |
| `skills/pheasant-retrieval`, `pheasant-ingest`, `pheasant-compose` | How to search, add content, and offload a composition |
| `skills/pheasant-research-log` | Check `prior_searches` before a web search and reuse what was already found |

The log is the **Agent research** tab of Captures and research in the web app.
Ask your agent "how do I use captures and agent research here?" and it calls
`get_capture_guide`, which answers from what you have set up.

The agent reads its own log with `agent_searches` and `prior_searches`.

## Offline and the spool

A region that cannot be reached does not lose events. The script writes each
event to a spool under `$CLAUDE_PLUGIN_DATA` (or `~/.pheasant-kb/spool`) with a
lock, and sends them when the region answers. An event is sent once: each has
an idempotency key from the tool use, so a replay after a retry is not logged
twice (`POST /trail/agent-events` replays never double).

## Where your agent's searches go

- `log_agent_search` records a search or fetch with its query, URL, results,
  agent, session, repository and the tool's use id.
- Stored results are masked by the same guard as everything else.
- `DELETE /agent-searches` removes your log by session, agent, repository,
  query, time, or all of it.

## Measured

`python -m pheasant_capture.benchmark --suite agent` replays tool calls with
and without the hook and reports the hook's added p95 (20 ms target), star to
receipt for 1,000 added pages (500 ms p95), the share of added pages found in
the top five (90%), and how long a removed page takes to leave search (60 s).

## Stated gaps

- Claude Code cloud sessions and Cowork cloud tasks need a region reachable on
  public HTTPS. The local tests cover the plugin's manifest and hook contract
  (`tests/test_capture_plugin.py`), not a cloud session.
- Cowork's **Customize → Plugins** install is checked by hand.
- Publishing the marketplace (Chrome Web Store, Edge, AMO, or enterprise
  sideloading, and whether `.claude-plugin/marketplace.json` goes in the public
  repository) is open; the plugin installs from a checkout today.
- The hook's `prior_searches` lookup is measured through `GET /agent-searches`
  with a query, which runs the same store read; the MCP tool itself is not
  timed by the runner.
