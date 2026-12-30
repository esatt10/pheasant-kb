# Use pheasant from a terminal

The `pheasant` command can do what the web app and MCP can, from any computer.
It suits an agent that works in a shell: nothing to configure, answers it can
pipe, and exit codes it can act on.

```bash
pip install git+https://github.com/esatt10/pheasant-kb
pheasant login https://kb.example.com     # asks for your key, kept for you alone
pheasant search "bilge pump fuse"
pheasant ask "What fuse does the bilge pump take?" --kb harbor
```

An agent, CI or a container sets variables instead of signing in:

| Variable | What it holds |
|---|---|
| `PHEASANT_REGION_URL` | The address. Without one: `http://127.0.0.1:8765` |
| `PHEASANT_PERSONAL_KEY` | A key from the web app's **Keys** page. `PHEASANT_API_TOKEN` works too |
| `PHEASANT_KNOWLEDGE_BASE` | The knowledge base to work in. `--kb` names another |

The key decides what you may do, as everywhere else in pheasant. It is never
printed, never follows a redirect, and is not sent over plain `http://` to an
address on the internet.

## The everyday commands

| Command | What it does |
|---|---|
| `pheasant search "words"` | Passages, pages, pictures and moments |
| `pheasant ask "question"` | An answer with its sources |
| `pheasant read PATH` | A document's text; `--page 4`, or `--start 90 --end 120` in seconds |
| `pheasant add TARGET` | A folder, repository, web page, video or podcast link |
| `pheasant upload PATH...` | Files and folders from this computer; `--wait` until they can be found |
| `pheasant browse SOURCE [FOLDER]` | What a source holds |
| `pheasant compose "request"` | A new file built from documented parts |
| `pheasant agent "words"` | Any change, in plain words |
| `pheasant sets run NAME` | A [set of steps](action-sets.md) you keep; `list`, `show`, `save`, `undo` |
| `pheasant media status` | What is being read, and what it cost |
| `pheasant sources`, `kbs`, `jobs` | Lists |

## Everything else

Every MCP tool is a command, with dashes for underscores. The list comes from
the pheasant you are signed in to, so it is always the right one.

```bash
pheasant tools                  # all of them
pheasant tools video            # those about video
pheasant get-graph-neighbors --help
```

For an HTTP route with no tool, `pheasant api` sends the request for you:

```bash
pheasant api --list evaluation
pheasant api GET evaluation/runs -q limit=5
pheasant api POST search --body '{"query": "fuse"}'
```

The leading `/` may be left out. In Git Bash on Windows leave it out, because
Git Bash rewrites it.

## Options and answers

- The option a command needs can come first without its name:
  `pheasant describe-source notes`.
- A list option is repeated: `--source-names notes --source-names code`.
- `--file text=note.md` reads an option from a file, and `--file text=-` from
  what is piped in. `--args '{...}'` gives them all as JSON.
- Search, ask and read print as text; everything else prints as JSON.
  `--json` prints the whole answer, `--field results.0.title` one part of it.
- `--out FILE` writes the answer, or the picture or file inside it.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 1 | Refused, or it failed; the reason is on stderr |
| 2 | The command was written wrongly |
| 3 | No pheasant answered |
| 4 | Sign in |
| 75 | Busy or not ready: try again |

`pheasant logout` forgets the address and key.

The commands that run a server (`serve`, `setup`, `sync`, `scan`, `eval` and
others in `pheasant --help`) read a configuration on the machine they run on
and need no key.
