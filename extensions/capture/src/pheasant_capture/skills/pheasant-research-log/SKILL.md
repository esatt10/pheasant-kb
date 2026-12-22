---
name: pheasant-research-log
description: Before searching the web, check what you already searched with prior_searches and reuse those results; record searches with log_agent_search when no hook does it for you.
---

# Your agent research log

Every search and fetch an agent makes for you is kept in your own log in your region.
Nobody else, an Admin included, can read it.

When the person asks how to use this, captures or the trail, call `get_capture_guide` and
give them the first step that is available and not done.

## Before a web search

1. Call `prior_searches(query, days=7)`.
2. If it returns searches, read their `results` and `kept` pages first. Search again only
   when they do not answer the question or are out of date.

## Recording

- With the `pheasant-kb` plugin installed, a hook records every search and fetch. Do not
  record them again.
- Without it, call `log_agent_search(tool, query or url, results, agent, session,
  idempotency_key)` after each one. The same `idempotency_key` is stored once.
- Keep a page you relied on with `add_page(url, markdown)`; it lands in your default
  knowledge base and shows as kept in the log.

## Reading and removing

- `agent_searches(session, agent, repo, knowledge_base, tool, query, run, date)` lists the log.
- `DELETE /agent-searches` with the same filters (or `all=true`) removes entries.

## Privacy

- Secrets in a query are masked before it is stored.
- Prompts are stored only when the repository's `.pheasant-kb` file says
  `log_prompts: true`. `log: off` there stops logging for that repository, and
  `knowledge_base: <name>` sends its uploads to that knowledge base.
