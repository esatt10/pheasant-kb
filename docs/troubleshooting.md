# Troubleshooting

Start with **Admin → System → Health**, or from the folder that holds `compose.yaml`:

```bash
docker compose ps
docker compose exec api pheasant doctor
```

| Symptom | Cause | Fix |
|---|---|---|
| A container keeps restarting | It refused to start; its last log lines name the reason | `docker compose logs --tail 50 <service>` |
| Every page says the API refused | No token, or an old one | Paste the current token into **Connect API** ([Run the web UI](how-to/run-the-ui.md#troubleshooting)) |
| `port is already allocated` | Something else uses 8765 | Set `PHEASANT_PORT` in `.env` |
| The image cannot be pulled | The tag in `.env` does not exist, or the machine has no route to `ghcr.io` | Remove `PHEASANT_IMAGE`, or [install without internet](pheasant-kb/offline-install.md) |
| Captures, Slack, GTM or prepared work is missing | The published image has no extensions | [Build an image with them](pheasant-kb/index.md#add-extensions) |
| Answers stop with `SPEND_LIMIT_REACHED` | This month's model spending limit | **Admin → Spending and records → Limits** |
| Writes stop with `DISK_FULL` or `KNOWLEDGE_BASE_FULL` | The disk, or the knowledge base's own limit | [Upkeep](how-to/upkeep.md), or remove content |
| `REGION_WAKING` | The database is starting after a scale-to-zero | Retry after the seconds in `Retry-After` |

## A source is not indexed

1. **Activity** shows where the sync is: waiting, running, stalled or done.
   Nothing moving means no indexer is claiming it: `docker compose ps indexer`.
2. **Activity → Ingest** names each file that could not be read and what would
   fix it.
3. A folder must be mounted into the containers and sit under an allowed root.
   See [Index a folder on the host](pheasant-kb/configure.md#index-a-folder-on-the-host).
4. An `include` or `exclude` pattern may be leaving everything out.

Changes in a mounted folder can go unseen on macOS and Windows, where Docker
does not pass every file event on. The scheduled sync finds them; press **Sync**
to do it now.

## Results look stale or wrong

A `repair` sync rebuilds what is missing. A `full` sync reads one source again
from the start:

```bash
docker compose exec indexer pheasant sync -c /config/pheasant.yaml --source <source> --mode repair
docker compose exec indexer pheasant sync -c /config/pheasant.yaml --source <source> --mode full
```

`--mode validate_only` checks that a source can be read and writes nothing. If
an answer itself is wrong, [correct it](how-to/corrections.md).

## Images and audio

- They are read only when a source's `include` patterns admit them, for example
  `"**/*.png"`.
- Without a model, a placeholder is indexed. Put the real text beside the file
  as `<file>.caption.txt` or `<file>.transcript.txt`, or connect a model.
  See [Images and audio](how-to/multimodal-ingest.md).
- An unchanged file is not read again unless you run a `full` sync.

## Embeddings fail

Text and graph search keep working. Check the provider's key and address under
**Admin → Answers and models**. After changing the model, see
[Switch the embedding model](how-to/switch-embedding-models.md).

## Two stacks

Two stacks must not share a `/state` volume or a database. Give the second its
own `COMPOSE_PROJECT_NAME`, `PHEASANT_PORT` and `pheasant.name`.
