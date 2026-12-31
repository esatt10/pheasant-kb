# MCP client setup

Every pheasant region serves MCP at `/mcp` (streamable HTTP) on the api tier,
and every call carries the API token as a bearer header. With pheasant-kb
running ([Run pheasant-kb](pheasant-kb/index.md)) that is
`http://127.0.0.1:8765/mcp`. Read the token with:

```bash
docker compose exec api sh -c 'cat /run/pheasant/secrets/api-token'
```

On a region that signs in with Entra, an MCP client that supports OAuth signs
in instead of sending the shared token ([Host a region](how-to/hosted-regions.md)).

## Claude Code

```bash
claude mcp add --transport http pheasant http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(docker compose exec -T api sh -c 'cat /run/pheasant/secrets/api-token')"
```

## VS Code

Copy the template, which asks for the token once and keeps it in VS Code's
secret storage:

```bash
mkdir -p .vscode
cp examples/vscode/mcp.json .vscode/mcp.json
```

```json
{
  "inputs": [
    {"type": "promptString", "id": "pheasant-token", "description": "pheasant API token", "password": true}
  ],
  "servers": {
    "pheasant": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {"Authorization": "Bearer ${input:pheasant-token}"}
    }
  }
}
```

Then run **MCP: List Servers**, start `pheasant`, and use its tools from Chat
in Agent mode. `.vscode/mcp.json` is user-specific; do not commit it.

## Cursor and other clients

Any client that speaks streamable HTTP takes the same URL and an
`Authorization: Bearer <token>` header. The tools are listed in
[MCP tools and resources](mcp_tools.md).

## What an agent loads

`/mcp` lists about ten everyday tools and three that find and call the rest
(`find_tools`, `use_read_tool`, `use_tool`), about 5 KB instead of over 200 KB.
You change nothing for that. If your client searches tools itself, or you want
to approve each tool by name, connect `/mcp/all`, which lists every one.

An agent that searches, reads, answers and adds content does not need the
operator's tools. Point it at `/mcp/agent` instead of `/mcp`
(`http://127.0.0.1:8765/mcp/agent`, same header): it can find and call only the
39 core tools, with the same sign-in. An extension's own tools are at
`/mcp/<extension>` (for example, `/mcp/gtm`). Over stdio, add
`--profile agent` to `pheasant client-config`. The full list is
[Smaller tool lists: profiles](mcp_tools.md#smaller-tool-lists-profiles).

## One knowledge base, a selection, or the workspace

A region holding several knowledge bases serves each at its own URL:
`/k/<kb>/mcp` acts on that knowledge base alone (tools no longer need its
name), `/mcp/workspace` on every one you can see, and
`/mcp/workspace?kb=a,b` on a selection. On the last two, `search_context` and
`search_context_batch` with no knowledge base search them all in one
retrieval, each holding a share of the results and every hit tagged with its
knowledge base; any other tool that acts on one must name it. `/mcp` is
unchanged. Add `/agent` for the agent tool set (`/k/<kb>/mcp/agent`,
`/mcp/workspace/agent`), and over stdio pass `--knowledge-base <kb>` or
`--workspace [a,b]` to `pheasant client-config` (and `pheasant mcp`). See [Knowledge bases](how-to/knowledge-bases.md#an-mcp-url-per-knowledge-base).

## stdio, inside the api container

A client that only speaks stdio can run the server inside the api container,
which needs no token because `docker exec` already is the operator's access:

```bash
pheasant client-config vscode --container-name pheasant-kb-api-1 --output .vscode/mcp.json
pheasant client-config claude-code --mode docker-exec --container-name pheasant-kb-api-1 -o .mcp.json
```

Both emit `docker exec -i <container> python -m pheasant mcp --config
/config/pheasant.yaml --transport stdio`.
