# Give a local stack a web address

pheasant-kb answers only on the machine it runs on. This page gives that same
stack one HTTPS address that works from a phone, another computer or an
application, with no port opened on your router and no server to rent. Every
caller still needs the API key in your `.env`.

It uses [Tailscale Funnel](https://tailscale.com/kb/1223/funnel). A small
container on the stack's network opens an outgoing connection to Tailscale,
which passes visitors of `https://pheasant.<your tailnet>.ts.net` down it. The
certificate lives on your machine, so Tailscale relays traffic it cannot read.

## What runs

| Service | What it does |
|---|---|
| `gateway` | nginx in front of the API. It hides `/metrics` and `/internal/`, limits each caller to 50 requests a second (200 in a burst), and passes streaming answers, voice and uploads up to 1 GB straight through. |
| `public-check` | Runs once before the address is started. It asks the gateway for your knowledge bases with no key, with a wrong key and with the right one, and stops the start unless only the last is served. It also refuses a key shorter than 32 characters. |
| `tailscale` | Holds the address and its certificate. It shares a network with the gateway and nothing else: not the database, not the indexer. |

`http://127.0.0.1:8765` keeps working on the machine itself.

## Set it up

1. Create a [Tailscale](https://login.tailscale.com/start) account. The free
   plan is enough.
2. In its admin console, open **DNS** and turn on **MagicDNS** and **HTTPS
   Certificates**.
3. Still there, open **Access controls** and check that the policy file lets
   your devices use Funnel. Add this if it is missing:

   ```json
   "nodeAttrs": [
     { "target": ["autogroup:member"], "attr": ["funnel"] }
   ]
   ```

4. Add the overlay to `.env`, after any you already use. On Windows the
   separator is `;`, elsewhere it is `:`.

   ```bash
   COMPOSE_FILE=compose.yaml;deploy/compose/docker-compose.public.yml
   PHEASANT_API_TOKEN=<openssl rand -hex 32, or the key you already use>
   PHEASANT_PUBLIC_NAME=pheasant
   ```

5. Start it, then open the sign-in link it prints and approve the machine:

   ```bash
   docker compose up -d
   docker compose logs tailscale | grep "login.tailscale.com"
   ```

   In PowerShell use `| Select-String "login.tailscale.com"`. To skip the link,
   put an auth key from the admin console in `TS_AUTHKEY` before the first
   start and remove it afterwards: the sign-in is kept on the
   `pheasant-tailscale` volume.

6. In the admin console, open the new machine's menu and choose **Disable key
   expiry**. Otherwise the address stops working when the sign-in expires.

Read the address back at any time:

```bash
docker compose exec tailscale tailscale funnel status
```

The first visit can take a minute while the certificate is issued. The machine
name and the address are written to the public certificate log, so pick a
`PHEASANT_PUBLIC_NAME` you do not mind strangers seeing.

## Connect to it

| From | How |
|---|---|
| A browser or phone | Open the address, choose **Connect API** and paste the key. |
| An application | Send `Authorization: Bearer <key>` to `https://pheasant.<your tailnet>.ts.net`. |
| Claude Code | `claude mcp add --transport http pheasant https://pheasant.<your tailnet>.ts.net/mcp --header "Authorization: Bearer $PHEASANT_API_TOKEN"` |
| VS Code and other MCP clients | The same `/mcp` address and header. The UI's connect panel writes the configuration out for you. |

An MCP client that can only sign in, and has no place for a header, cannot use
the API key. It needs [Microsoft sign-in](hosted-regions.md) on the region.

The key opens every knowledge base that is not private. A private one opens
only for the person it belongs to, as it does on a hosted region.

## Keep it reachable

The address answers only while the machine is awake and Docker is running.

- Set the machine not to sleep while it is plugged in.
- In Docker Desktop, turn on **Start Docker Desktop when you sign in**. It does
  not start before somebody signs in to Windows, so sign in after a restart.
- Every service restarts by itself once Docker is up.

## Rotate the key, or stop sharing

Change `PHEASANT_API_TOKEN` in `.env` and run
`docker compose up -d --force-recreate`. The old key stops working at once.

To take the address down and keep the stack:

```bash
docker compose stop tailscale
```

`public-check` guards the start, not a running address: when it fails on a
stack that is already public, the earlier `tailscale` container keeps running
until you stop it.

To remove it for good, take the overlay out of `COMPOSE_FILE`, run
`docker compose up -d --remove-orphans`, and delete the machine in the
Tailscale admin console.

## When it does not work

| You see | What to do |
|---|---|
| `public address check failed` | `docker compose logs public-check` names what the gateway answered. A short key is the usual cause. |
| No sign-in link in the log | The machine is signed in already, or cannot reach `controlplane.tailscale.com`. |
| `tailscale` stays unhealthy | It is waiting for the sign-in. |
| The address does not resolve | Funnel is not allowed for the machine (step 3), or HTTPS certificates are off (step 2). |
| `429` | One caller passed the rate limit. Edit `rate` in `deploy/compose/public/gateway.conf`. |

nginx is licensed BSD-2-Clause and Tailscale's client BSD-3-Clause. Both run as
unmodified upstream images, pinned by digest.
