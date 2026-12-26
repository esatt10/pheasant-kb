# Run it entirely on your own servers

`deploy/compose/self-hosted.yaml` is pheasant-kb with every model call going to
an address inside your network and nothing else allowed out. The topology is
the flagship's; only what it calls differs. It is generated from
`deploy/compose/answers/self-hosted.json`, like the flagship's configuration.

## What it needs from you

Two OpenAI-compatible model servers on the stack's network. Pheasant ships
neither, so the choice of server and model, and its licence, are yours.

| Capability | Address in the profile | Model id |
|---|---|---|
| Answers, planning, grading | `http://chat-model:8000/v1` | `local-chat` |
| Embeddings (1,024 dimensions) | `http://embedding-model:8000/v1` | `local-embeddings` |

Serve each model under that name, or edit the answer file and regenerate with
`pheasant setup --answers deploy/compose/answers/self-hosted.json`. The key is
`PHEASANT_LOCAL_MODEL_KEY` (any value for a server that checks none).

These are separate capabilities, each off or local in the profile:

| Capability | In the profile |
|---|---|
| Decisions API judgements | off; the chat model grades instead |
| Image captions, transcription | the offline stub; an authored `.caption.txt` or `.transcript.txt` still counts |
| Dictation, web research | off |
| Telemetry export | off; `/metrics` and the usage ledger stay inside |
| Sign-in | the API token; an identity provider inside your network works, a hosted one must be allowed |

## Start it

```bash
export PHEASANT_KB_CONFIG=./deploy/compose/self-hosted.yaml
docker compose -f compose.yaml -f deploy/compose/docker-compose.self-hosted.yml up -d
```

The overlay puts every service on a Docker network with no route out. The api
alone also joins a second network, because Docker cannot publish a port from an
internal one, and the check below covers it. Attach the model servers to the
stack's `default` network under the two names above.

## Check where it would call

```bash
pheasant egress -c deploy/compose/self-hosted.yaml
```

It lists every address the configuration would call, with the capability, the
model and the setting that names it, and exits 1 when one is neither local nor
allowed. Local means loopback, a private address, a bare service name or a name
ending in `.internal`, `.local`, `.lan`, `.svc`, `.localhost` or `.home.arpa`.
`--allow HOST` and `--json` are for a pipeline.

With `security.outbound.mode: listed` the region holds itself to that:

- it refuses to start while its configuration names an outside address;
- a call to an unlisted name or public address fails inside the process, a
  source someone adds later included;
- a git clone of an unlisted host is refused before git runs.

A hosted-provider key left in the environment changes nothing: no provider is
chosen automatically, and there is no fallback to one.

The process check covers calls made through Python. Native libraries and child
programs are held by the internal network, so keep both. A firewall on the host
is the boundary to audit.

## When a local model stops

| What stops | What the region does |
|---|---|
| Chat | The answer says the model could not be reached and lists the matching passages with their citations. |
| Embeddings | Search answers from text and graph. Indexing reports the failure and embeds what it owes when the server returns. |

## Move it to another host

1. Set `PHEASANT_BACKUP_PASSPHRASE` in `.env`, then
   `docker compose run --rm backup` ([Operate](operate.md)).
2. On the new host, check out the same release, load the images named in the
   backup's `backup.txt`, and copy the backup folder into `./backups`.
3. `docker compose run --rm restore <name>`. It compares the row counts with
   the ones the backup recorded and prints how long it took.

The backup holds the configuration it ran with as `config.yaml`.
