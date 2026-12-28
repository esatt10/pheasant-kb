# Run the web UI (and keep it up to date)

The web UI is a static React bundle (`ui/`) baked into the pheasant image and
served by the **api** tier at <http://127.0.0.1:8765>. It has no server of its
own: it calls the same HTTP API agents and your applications call, with the
API token you paste into **Connect API**. There is no separate UI container.

## Open it

With pheasant-kb running ([Run pheasant-kb](../pheasant-kb/index.md)):

1. Go to <http://127.0.0.1:8765>.
2. Paste the token into **Connect API**:

    ```bash
    docker compose exec api sh -c 'cat /run/pheasant/secrets/api-token'
    ```

The browser keeps the token for the session only. On a region that signs in
with Entra, **Sign in** replaces the token ([Host a region](hosted-regions.md)).

A deep link (`/sources`, `/activity`, `/artifacts`, `/admin`; the old `/syncs` redirects to Activity) reloads into the app
rather than the API route of the same name: a document navigation gets the UI,
`fetch()` and `curl` get the API.

## Getting around

**Agent** comes first, in its own section: it works across every knowledge base
you can open ([Talk to the agent](talk-to-the-agent.md)). The five places below
it belong to the open knowledge base and keep their order at every width:
**Ask**, **Sources**, **Graph**, **Artifacts** and **Activity**. On a phone they
are a bar along the bottom edge; from 600px they are a rail on the left,
labelled from 1240px. Everything else is under **More**: Watches, Scheduled,
Knowledge gaps, Quality, Tuning (Admins), All knowledge bases, Knowledge Builder, Admin, and any
extension's pages.

- **Command bar:** Ctrl K or ⌘K, or the search button in the top bar, jumps to
  a place, runs an action (sync everything, connect an agent, switch theme),
  syncs one source, asks a question or opens a search hit. Arrow keys move,
  Enter runs and Escape closes.
- **Artifacts:** what was saved, what agents found, **Proposed records** that
  Pheasant noticed from the questions people ask (accept or reject each one),
  and what agents are told.
- **Activity:** every sync, export, cleanup and extension run, from the moment
  you press it until it finishes: *Requested*, *Waiting*, *Claimed*, *Running*,
  *Stalled* or *Done*, with its outcome. **History** holds the sync pipelines
  and schedules that used to be the Syncs page (`/syncs` redirects there).
  Agents read the same list with `list_activity`, and scripts with
  `GET /activity` or `GET /activity/stream`.
- **Sources:** each row has one main button, **Sync**, and a ⋯ menu for the
  rest.
- **Ask:** the **Taxonomy** panel beside the chat starts with your sources:
  tick the ones to ask, sync one, or open one for its folders and files. On a
  phone, floating buttons over the chat open Taxonomy and the answer settings,
  and **Chat** in Taxonomy returns. A folder or an open file there shows one line of
  header; **⋯** opens the rest: search only here, export, omit, older versions,
  where it was used, and Remove.

## Develop the UI

Hot reload against a running pheasant-kb:

```bash
cd ui
npm ci
npm run dev            # http://localhost:5173
```

The dev server proxies `/api/*` to `http://localhost:8765`. Point it elsewhere:

```bash
PHEASANT_API_BASE=http://localhost:9000 npm run dev
```

Before opening a PR:

```bash
npm run typecheck
npm run build
```

The browser tests (`tests/test_mcp_app_expand.py`,
`tests/test_dictation_browser.py`) run against the built bundle in Chromium.

## Getting the current UI

The UI is built from the same commit as the rest of the image and moves with
it, so upgrading pheasant-kb upgrades the UI:

```bash
docker compose pull && docker compose up -d
```

| Situation | What happens | Do this |
|---|---|---|
| `compose.yaml` pins an older image | The api serves the bundle that image was built with | Update the pin, or set `PHEASANT_IMAGE` in `.env` |
| A local image of the same tag | Compose does not rebuild it | `docker compose build api && docker compose up -d` from a clone |
| The browser cached an old bundle | The hashed asset names change with each build, so a reload fetches the new ones | Hard-reload once |

## Verify it worked

Work down this list; the first failure tells you which layer is broken.

```bash
TOKEN=$(docker compose exec -T api sh -c 'cat /run/pheasant/secrets/api-token')
# 1. The api is alive (no token needed)
curl -fsS http://127.0.0.1:8765/health
# 2. The token is accepted and the region is ready
curl -fsS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ready
# 3. Something is indexed
curl -fsS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/knowledge-base/overview
# 4. The bundle is served
curl -fsSI http://127.0.0.1:8765/ | head -1
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Every panel says the API refused | No token, or an old one | Paste the current token into **Connect API** (it changes only if the `pheasant-secrets` volume is deleted) |
| A banner says the region is waking | The database is starting after a scale-to-zero | It clears by itself once every part reports ready (`GET /region/status`) |
| Activity shows a sync as waiting and nothing moves | No indexer is draining the queue | `docker compose ps indexer`; `GET /queue` shows the depth |
| The page is up, the canvas is empty | Nothing indexed yet | Add a source, then watch it in **Activity** |
| `port is already allocated` | 8765 in use | Set `PHEASANT_PORT` in `.env` |

## On a phone's home screen

**Share → Add to Home Screen** on an iPhone (or **Install app** in Chrome)
gives the region its own icon and opens it without browser controls. The icons
and `manifest.webmanifest` are the only files besides the app's own that are
served without a sign-in. A sign-in lasts for that window: closing the app
fully asks for it again.

## What a page keeps between visits

Every page shares one cache of what it last read, held in memory for half an
hour. Coming back to a page shows that at once and refreshes it behind; two
parts of the app asking for the same thing make one request. The cache holds
one person in one knowledge base: switching either, signing out, or an expired
session empties it. Leaving a page cancels its requests, except the first load
of a main list, which finishes so the next visit has it. Polling pauses in a
hidden tab, slows after two minutes without input, and never runs faster than
a third of the time its request takes.
