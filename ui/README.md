# pheasant web app

The React + Vite source of the web app. It is built into the pheasant image and
served by the api tier on port `8765`; there is no separate UI container. It
calls the same HTTP API your own applications and agents call.

- Using it: [Ask your knowledge base](../docs/how-to/chat-and-ui.md) and
  [Talk to the agent](../docs/how-to/talk-to-the-agent.md).
- Opening it, upgrading it and fixing a stale page:
  [Run the web UI](../docs/how-to/run-the-ui.md).
- Rules for every screen: [UI guidelines](../docs/ui-guidelines.md).
- Pages added by an extension: [Extension protocol](../docs/extensions.md#browser-and-image-integration).

## Develop

```bash
npm ci
npm run dev        # http://localhost:5173, sending /api to localhost:8765
```

`PHEASANT_API_BASE=http://localhost:9000 npm run dev` points it elsewhere.

## Build and check

```bash
npm run typecheck
npm test
npm run build      # writes dist/ and checks the size budget
```

| Variable | Default | Purpose |
|---|---|---|
| `PHEASANT_BUILD_EXTENSIONS` | none | Extension pages to include, for example `gtm,workplace,capture,always-on` |
| `PHEASANT_BUNDLE_BUDGET_KB` | `250` | The largest gzipped main bundle the build accepts |
| `VITE_PHEASANT_API_BASE` | `/api` | Where the API lives. Empty calls the address the page came from |
| `VITE_PHEASANT_GRAPH_NODE_LIMIT` | `1200` | Nodes per graph request |
| `VITE_PHEASANT_GRAPH_LINK_LIMIT` | `3600` | Links per graph request |

An api process serves a build elsewhere with `PHEASANT_UI_DIST=<path to dist>`.
The browser tests in `tests/` use the same variable.
