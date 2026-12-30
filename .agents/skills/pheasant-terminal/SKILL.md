---
name: pheasant-terminal
description: Use a running Pheasant from a shell with the pheasant command, with no MCP connection to set up. Use when an agent works in a terminal, a script or CI and needs to search or ask a Pheasant knowledge base, read a page or a moment of a video, add or upload content, or change anything the web app can change, or when the Pheasant MCP server is not connected.
---

# Use Pheasant from a shell

`pheasant` speaks to a running Pheasant with your key, and may do exactly what
that key may do. Set `PHEASANT_REGION_URL` and `PHEASANT_PERSONAL_KEY`, or ask
the person to run `pheasant login URL`. Never print the key, put it in a
command, or ask for it in chat. Set `PHEASANT_KNOWLEDGE_BASE`, or pass `--kb`,
to stay in one knowledge base; `pheasant kbs` lists them.

## Look things up

```bash
pheasant search "bilge pump fuse" --max-results 5
pheasant ask "What fuse does the bilge pump take?"
pheasant read manual.pdf --page 4
pheasant read service.mp4 --start 90 --end 120
```

Add `--json` when you will parse the answer, or `--field results.0.node_id`
for one part of it. Keep output small: ask for few results before many.

## Find any other command

`pheasant tools WORD...` lists the commands about those words, and
`pheasant NAME --help` says what one takes. Every MCP tool is a command, with
dashes for underscores, so another skill's `wait_for_sync(source_name=...)` is
`pheasant wait-for-sync --source-name ...`. `pheasant api --list WORD` finds an
HTTP route, and `pheasant api GET sources` calls it.

Long text goes in through a file: `--file text=note.md`, or `--file text=-`
for a pipe.

## Add content, then wait

```bash
pheasant upload ./notes --source team-notes --wait
pheasant add https://example.com/docs
```

`upload --wait` returns when the files can be found by meaning; `--wait words`
returns sooner. After `add`, wait with `pheasant wait-for-sync` before you rely
on the content, and tell the person what could not be read.

## Act on the exit code

0 done · 1 refused or failed · 2 written wrongly · 3 no Pheasant answered ·
4 sign in · 75 try again shortly. The reason is on stderr. On 1, do not look
for another way around a refusal: tell the person. On 4, ask them to sign in.

Before a command that removes or publishes something, check with the person
unless they asked for exactly that. `pheasant tools --json` marks the commands
that change things with `"changes": true`.
