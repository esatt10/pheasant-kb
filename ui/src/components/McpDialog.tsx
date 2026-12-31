import { Button, Select } from "./form";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { McpInfo } from "../api/types";
import { A2AConnect } from "./A2AConnect";
import { CopyLine } from "./CopyLine";

function Profiles({ info }: { info: McpInfo }) {
  const profiles = info.profiles ?? [];
  if (!profiles.length) return null;
  const remote = info.mode === "remote" && info.streamable_http_url;
  return (
    <div className="section" data-testid="mcp-profiles">
      <h3 className="section__title">Fewer tools for agents</h3>
      <p className="muted small" style={{ margin: "0 0 8px" }}>
        The usual address already lists only a few tools and finds the rest when they are
        needed. These serve a smaller set. For a client that searches tools itself, add{" "}
        <code>/all</code> to list every one.
      </p>
      {profiles.map((profile) => (
        <div key={profile.name} data-testid={`mcp-profile-${profile.name}`} style={{ marginTop: 10 }}>
          <div className="small" style={{ marginBottom: 4 }}>
            <code>{profile.name}</code>{" "}
            <span className="muted">
              · {profile.tools} tools · {profile.description}
            </span>
          </div>
          <CopyLine
            command={
              remote && profile.url
                ? profile.url
                : `pheasant client-config claude-code -c ${info.config_path} --profile ${profile.name} -o .mcp.json`
            }
          />
        </div>
      ))}
    </div>
  );
}

type Scope = "this_knowledge_base" | "workspace" | "selection";

const SCOPES: { id: Scope; label: string; note: string }[] = [
  {
    id: "this_knowledge_base",
    label: "This knowledge base",
    note: "Every tool acts here, and a call naming another knowledge base is refused.",
  },
  {
    id: "workspace",
    label: "Workspace",
    note: "A search that names no knowledge base searches them all at once, each kept to a fair share of the results and tagged with where it came from. A tool that acts on one asks which.",
  },
  {
    id: "selection",
    label: "A selection",
    note: "The workspace, narrowed to the knowledge bases you list after kb=.",
  },
];

function Scopes({ info }: { info: McpInfo }) {
  const urls = info.knowledge_base_urls;
  const stdio = info.stdio_scopes;
  const [scope, setScope] = useState<Scope>("this_knowledge_base");
  const [profile, setProfile] = useState<string>("");
  if (!urls && !stdio) return null;
  const remote = info.mode === "remote" && urls;
  const chosen = SCOPES.find((entry) => entry.id === scope) ?? SCOPES[0];
  const profiles = Object.keys(urls?.profiles ?? {});
  let line: string | null = null;
  if (remote && urls) {
    if (scope === "selection") {
      const base = profile ? urls.profiles?.[profile]?.workspace : urls.workspace;
      line = base ? `${base}?kb=<knowledge base>,<knowledge base>` : urls.selection;
    } else {
      line = (profile ? urls.profiles?.[profile]?.[scope] : urls[scope]) ?? null;
    }
  } else if (stdio) {
    const flags = stdio[scope];
    if (flags) {
      const extra = profile ? ` --profile ${profile}` : "";
      line = `pheasant client-config claude-code -c ${info.config_path}${extra} ${flags.join(" ")} -o .mcp.json`;
    }
  }
  return (
    <div className="section" data-testid="mcp-scopes">
      <h3 className="section__title">Which knowledge bases</h3>
      <div className="tabs" role="tablist" aria-label="Which knowledge bases the agent reaches">
        {SCOPES.map((entry) => (
          <Button variant="plain"
            key={entry.id}
            type="button"
            role="tab"
            aria-selected={scope === entry.id}
            className={scope === entry.id ? "tab active" : "tab"}
            onClick={() => setScope(entry.id)}
          >
            {entry.id === "this_knowledge_base" && urls ? urls.knowledge_base : entry.label}
          </Button>
        ))}
      </div>
      <p className="muted small" style={{ margin: "8px 0" }}>
        {chosen.note}
      </p>
      {profiles.length ? (
        <label className="field small" style={{ marginBottom: 8 }}>
          <span>Tools</span>
          <Select plain value={profile} onChange={(event) => setProfile(event.target.value)}>
            <option value="">All tools</option>
            {profiles.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </Select>
        </label>
      ) : null}
      {line ? (
        <CopyLine command={line} />
      ) : (
        <p className="muted small">Open a knowledge base to connect an agent to it alone.</p>
      )}
    </div>
  );
}

function RemoteConnect({ info, url }: { info: McpInfo; url: string }) {
  const auth = info.auth ?? { oauth: false, api_token: false, personal_keys: false, provider: null };
  const configs = info.client_configs;
  return (
    <>
      <div className="section">
        <h3 className="section__title">Server URL</h3>
        <CopyLine command={url} />
        <p className="muted small" style={{ margin: "10px 0 0" }}>
          {auth.oauth
            ? `Clients sign in${auth.provider ? ` with ${auth.provider}` : ""}: the first call opens a browser, you sign in, then allow the client on this region's consent page. No key to paste.`
            : auth.api_token
              ? "Clients send this region's API token as a bearer header."
              : "This region accepts unauthenticated clients."}
          {auth.personal_keys
            ? " A client that cannot open a browser can send a personal key (Connect API → Personal keys) as Authorization: Bearer."
            : ""}
        </p>
      </div>

      {configs["claude-code-command"] ? (
        <div className="section">
          <h3 className="section__title">Claude Code</h3>
          <CopyLine command={configs["claude-code-command"]} />
          {auth.oauth ? (
            <p className="muted small" style={{ margin: "10px 0 0" }}>
              Then run <code>/mcp</code> in Claude Code and choose <strong>Authenticate</strong>.
            </p>
          ) : null}
          {configs["claude-code"] ? (
            <>
              <p className="muted small" style={{ margin: "10px 0 6px" }}>
                Or commit it for a project, as <code>.mcp.json</code>:
              </p>
              <pre className="content-block">{configs["claude-code"]}</pre>
            </>
          ) : null}
        </div>
      ) : null}

      <Profiles info={info} />
      <Scopes info={info} />

      {configs.vscode ? (
        <div className="section">
          <h3 className="section__title">VS Code</h3>
          <p className="muted small" style={{ margin: "0 0 6px" }}>
            <code>.vscode/mcp.json</code> (or <strong>MCP: Add Server… → HTTP</strong> with the URL):
          </p>
          <pre className="content-block">{configs.vscode}</pre>
        </div>
      ) : null}

      <div className="section">
        <h3 className="section__title">Claude apps</h3>
        <p className="muted small" style={{ margin: 0 }}>
          In Claude (web, desktop or Cowork), open <strong>Settings → Connectors → Add custom connector</strong>,
          paste the server URL{auth.oauth ? `, and connect: it signs you in${auth.provider ? ` with ${auth.provider}` : ""}` : ""}.
        </p>
      </div>
    </>
  );
}

export function McpDialog({ onClose }: { onClose: () => void }) {
  const info = useQuery({ queryKey: ["mcp-info"], queryFn: api.mcpInfo });
  const [way, setWay] = useState<"mcp" | "a2a">("mcp");
  const navigate = useNavigate();

  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal modal--wide" onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>Connect an agent</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </header>

        <div className="tabs" role="tablist" aria-label="How the agent connects">
          {(["mcp", "a2a"] as const).map((entry) => (
            <Button
              variant="plain"
              key={entry}
              type="button"
              role="tab"
              aria-selected={way === entry}
              className={way === entry ? "tab active" : "tab"}
              onClick={() => setWay(entry)}
            >
              {entry === "mcp" ? "MCP" : "A2A"}
            </Button>
          ))}
        </div>

        {way === "a2a" ? (
          <A2AConnect
            info={info.data}
            onOpenAgents={() => {
              onClose();
              navigate("/admin?tab=agents");
            }}
          />
        ) : info.isLoading ? (
          <p className="muted small">
            <span className="spinner" /> Loading…
          </p>
        ) : info.isError ? (
          <div className="banner banner--error">{(info.error as Error).message}</div>
        ) : info.data ? (
          <>
            {!info.data.enabled ? (
              <div className="banner banner--warn">
                MCP is disabled in this config (<code>server.mcp.enabled</code>).
              </div>
            ) : null}

            {info.data.mode === "remote" && info.data.streamable_http_url ? (
              <RemoteConnect info={info.data} url={info.data.streamable_http_url} />
            ) : (
              <>
                <div className="section">
                  <h3 className="section__title">Add to Claude Code or Cursor</h3>
                  <CopyLine command={`pheasant client-config claude-code -c ${info.data.config_path} -o .mcp.json`} />
                  {info.data.streamable_http_url ? (
                    <>
                      <p className="muted small" style={{ margin: "10px 0 6px" }}>
                        Or connect over streamable HTTP:
                      </p>
                      <CopyLine command={info.data.streamable_http_url} />
                    </>
                  ) : null}
                </div>

                {info.data.client_configs["claude-code"] ? (
                  <div className="section">
                    <h3 className="section__title">.mcp.json</h3>
                    <pre className="content-block">{info.data.client_configs["claude-code"]}</pre>
                  </div>
                ) : null}

                <Profiles info={info.data} />
                <Scopes info={info.data} />
              </>
            )}

            <div className="section">
              <h3 className="section__title">
                Tools an attached agent gets ({info.data.tools.length})
              </h3>
              <table className="data-table">
                <tbody>
                  {info.data.tools.map((tool) => (
                    <tr key={tool.name}>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <code>{tool.name}</code>
                      </td>
                      <td className="muted small">{tool.description}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}
