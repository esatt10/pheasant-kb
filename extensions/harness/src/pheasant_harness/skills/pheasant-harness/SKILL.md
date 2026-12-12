---
name: pheasant-harness
description: Start, follow and collect a verified harness run on a Pheasant region over MCP. Use when an agent connected to /mcp/agent, /mcp/harness or /mcp wants the region to build something and check it (answer, summarize, build_content, code_change) instead of composing it in its own context, or needs to follow a run's events, read its result, or find out why it is waiting.
---

# Run work through the harness, then collect it

The harness is Pheasant's agentic runtime. A run is durable: the region
investigates the material you name, builds the result in a sandbox, has an
independent verifier check it by its exact digest, and delivers it. Your
agent starts it, follows it and reads what it made; it does not build the
result in its own context.

## 1. Read the contract once

`harness_contract(knowledge_base)` says what this region supports: the
workloads and each one's definition of done, the delivery adapters and what
each can promise, the resolvers, sandbox isolation and the run states. Read
it before the first run rather than guessing a `RunRequest` field.

## 2. Start a run

`harness_start_run(knowledge_base, request, client_key)`:

- `request.workload`: `answer`, `summarize`, `build_content` or `code_change`.
- `request.question`: what to do, in words (up to 8,000 characters).
- `request.inputs`: registration ids to work from (`harness_register` makes
  one from `file://…` or `pheasant://<source>/<prefix>`;
  `harness_list_registrations` lists them). `request.fixtures` are
  registrations only the verifier may read.
- `request.acceptance`: criteria the verifier checks, beside the workload's
  own definition of done.
- `request.budget`, `request.destination`: limits and where the result goes;
  the defaults are safe.
- `client_key`: your idempotency key. The same key with the same request
  returns the same run, so a retry after a dropped connection does not start
  a second one. The same key with a different request is refused.

Everything else in `RunRequest` is optional; leave it out unless the
contract or the task calls for it.

## 3. Follow it

- `harness_run_events(knowledge_base, run_id, after_seq, limit)` is the
  journal, gap-free: pass the last `seq` you saw as `after_seq` and you miss
  nothing. Prefer it to polling status.
- `harness_wait_run(knowledge_base, run_id, after_seq, timeout)` is the same
  journal as a long poll: it answers as soon as the run writes past
  `after_seq` or finishes (`timed_out: false`), or after `timeout` seconds
  (at most 55) with no events. Call it in a loop with `next_after_seq`; it
  replaces sleeping between status calls.
- `harness_run_status(knowledge_base, run_id)` is the state, the budget spent
  and remaining, effects and, at the end, the handoff.

States: `accepted -> running <-> verifying -> delivering -> succeeded`, with
`waiting`, `reconciling`, `partial`, `failed` and `cancelled` beside them.

- `waiting` on an approval: a write through a connection needs an operator's
  `harness_decide_approval`. That tool is on `/mcp/harness` and `/mcp`, not
  `/mcp/agent`; tell the user rather than approving your own run.
- `waiting` on an uncertain external effect: an operator records what
  happened with `harness_resolve_effect`, so the run never blindly repeats a
  write.
- `partial`: some of the work is delivered and the status says what is not.
  Report both.

## 4. Collect the result

When the run ends, `result.candidates` in `harness_run_status` maps each
target to the digest of what was built, `result.verdicts` says how its checks
came out, and `result.handoff` lists what is verified and what is not.
`harness_get_artifact(knowledge_base, run_id, digest)` reads one artifact (a
document, render, figure or code tree). The verification matrix, evidence and steps are
in `harness_get_run_detail`, which is large: read it when a check failed and
you need to know why, not on every run.

`harness_run_outputs(knowledge_base, run_id)` says what the run made and
where it went: for each deliverable its kind (`artifact`, `file`,
`connection`, `record`, or `draft` before anything is saved), the full folder
it was saved to (`location`, such as
`artifacts/2026/12/12/<person>/<run title>--<id>`), its files with sizes as a
list and a tree, and the links that open it (the Artifacts page, the folder in
the taxonomy view, a pull request). Tell the user that location, rather than
an artifact id they cannot open.

Cite what the run cites. Its evidence ids (`[E…]`) point at the exact
material it read, at a pinned revision.
