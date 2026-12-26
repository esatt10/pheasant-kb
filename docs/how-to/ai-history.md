# AI history: your conversations, in one private place

What you said to coding agents and chat products, and what they said back, kept
as rows only you can read. It is the last tab of **Captures and research**
(`/ai-history`), part of the `capture` extension.

Everything starts switched off. Nobody else can read any of it, Admins
included. It needs your own sign-in and `storage.row_security`; a shared token
cannot open it.

## Switch on live products

Open **AI history → Products** and switch on what you use. Then, on the computer
where you use it, with a personal key from the Access page:

```bash
pip install -e . -e ./extensions/capture
PHEASANT_PERSONAL_KEY=... pheasant capture agents --region https://kb.example.com
```

It shows each file it would change and asks first.

| Product | How it arrives |
|---|---|
| Claude Code | Its hooks. They run in the background, so a prompt does not wait. |
| Codex | Its hooks. Codex asks you to trust them: open `/hooks` in Codex and approve. |
| Antigravity, Gemini CLI | Their hooks. These products wait for a hook to finish, so each turn waits a fraction of a second. |
| Cowork | A plugin. The command writes it; add it in Claude's desktop app under Customize, Plugins. |

- `--only codex` picks products. `--yes` skips the question.
- `--backfill` also sends the last 30 days already on the computer.
- `--remove` takes every hook out again.
- A repository with `log: off` in a file named `.pheasant-kb` is never kept.
- When the region cannot be reached, lines wait on the computer and are sent
  later, once each.

Kept: your prompts, the replies, and each tool's name, target and whether it
worked. Not kept: hidden reasoning, incognito chats and, unless you switch it
on, the full output of tools. Secrets are masked before the first write.

## Add an export

ChatGPT, Claude chats and Gemini have no live route. **Show me how** on each
product says where to ask for the export. Add the file under **Add an export**:
you see how many conversations it holds, and how many are new, before anything
is stored. A file with more than 1% of a shape pheasant does not know is held
and changes nothing. Adding the same file twice stores each line once.

An export ZIP in Google Drive has to be downloaded first. Drive connections
belong to the region, so reading one from there could show one person another
person's export.

## Read it

- **Timeline**: sessions by day, in your own time zone, and your edits. Filters
  are in the address, so a view can be bookmarked.
- **Channels**: one per repository, project, GPT or Gem. Rename one, join two
  that are the same work, or take one out. The product's own name stays as
  "also known as", and search finds both.
- **Topics**: suggested once a day. Keep, rename or join one, and it is left
  alone from then on.
- **Patterns**: what you asked again, where two assistants disagreed, and
  assistants' lines your agents were given that you never judged.

Each line says who spoke: *You said*, *Assistant said*, *Tool returned*,
*Someone else* or *Product added*. **Confirm** keeps an assistant's line as your
own decision; **Mark wrong** says so wherever it is cited.

## Ask about it

An ordinary question does not read your AI history. Start with `@history`:

```text
@history what did I decide about the parser?
@history in "Kestrel restart": why did the probe fail?
```

When only an assistant said something, the answer says so.

## Give it to your agents

- MCP: `get_context_channel` returns a channel's brief or its exchanges within a
  size you set. `ai_history` reads the same views, renames and pauses.
  `search_context` takes `channel`, `topic`, `voices`, `since` and `until`.
- A2A: switch on the address under **Your agents**. It answers only your own
  signed-in agents and only reads. Anyone else gets "not found". Switching it
  off, or forgetting anything, ends its tasks.

## Take it out, bring it back

**Take everything out** gives a ZIP of an OKF 0.3 folder with each
conversation's turns as ATIF 2.0. Add that ZIP under **Add an export** to bring
it back, on this region or another. A nightly copy can also be kept on the
server, under `/exports/ai-history/`. Whoever runs the server can read that
folder, so it is off by default. Patterns has a Parquet download.

## Pause and forget

**Pause everything** stops new lines. **Forget…** counts first, then removes the
lines, their passages and vectors, records you confirmed from them and the
nightly copy, and a later export does not bring them back. A conversation deleted in a
product leaves search at once and is held 14 days. Conversations otherwise stay
until you delete them, or for the time you set under **What is kept**.

Trail never collects `claude.ai`, `chatgpt.com` or `gemini.google.com`.
