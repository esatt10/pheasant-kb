import { Button, Select, TextInput } from "./form";
import { FormEvent, useEffect, useState } from "react";
import {
  api,
  getApiToken,
  setApiToken,
  type AuthConfig,
  type AuthIdentity,
  type PersonalKey,
} from "../api/client";
import { leave } from "../api/person";
import { CopyLine } from "./CopyLine";
import { usePermissions } from "../state/permissions";

const METHOD_LABELS: Record<string, string> = {
  api_token: "shared token",
  entra_sso: "sign-in",
  entra_token: "sign-in token",
  personal_key: "personal key",
  mcp_oauth: "MCP sign-in",
};

export function signInLabel(provider?: string | null): string {
  return provider ? `Sign in with ${provider}` : "Sign in";
}

export function ApiTokenDialog({
  onClose,
  onSaved,
}: {
  onClose: () => void;
  onSaved: () => void;
}) {
  const [token, setToken] = useState(getApiToken);
  const [error, setError] = useState<string | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);

  useEffect(() => {
    api.authConfig().then(setConfig).catch(() => setConfig(null));
    if (getApiToken()) {
      api.me().then(setIdentity).catch(() => setIdentity(null));
    }
  }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!token.trim()) {
      setError("Paste a token to continue.");
      return;
    }
    setApiToken(token);
    onSaved();
    onClose();
  }

  async function disconnect() {
    if (identity?.auth_method === "entra_sso") {
      try {
        await api.signOut();
      } catch {
      }
    }
    setApiToken("");
    leave();
  }

  function signIn(provider?: string) {
    const next = window.location.pathname + window.location.search;
    const chosen = provider ? `&org=${encodeURIComponent(provider)}` : "";
    window.location.assign(`/auth/login?next=${encodeURIComponent(next)}${chosen}`);
  }

  const signedIn = Boolean(identity?.principal);

  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal modal--narrow" onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>Connect to this region</h2>
          <Button variant="icon" type="button" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </header>

        {signedIn ? (
          <p className="small">
            Connected as <strong>{identity?.display_name || identity?.principal}</strong>
            <span className="muted">
              {" "}
              via {METHOD_LABELS[identity?.auth_method ?? ""] ?? identity?.auth_method}
              {identity?.role ? ` · ${identity.role}` : ""}
            </span>
          </p>
        ) : null}

        {config?.entra && !identity?.person ? (
          <section className="auth-section">
            {(config.providers?.length ?? 0) > 1 ? (
              <>
                {config.providers!.map((one) => (
                  <Button key={one.id} variant="primary" className="auth-signin" type="button" onClick={() => signIn(one.id)}>
                    {signInLabel(one.name)}
                  </Button>
                ))}
              </>
            ) : (
              <Button variant="primary" className="auth-signin" type="button" onClick={() => signIn()}>
                {signInLabel(config.provider)}
              </Button>
            )}
            <p className="muted small">Use an account this region has granted access to.</p>
          </section>
        ) : null}

        {identity?.person ? <PersonalKeys /> : null}

        <form onSubmit={save} className="auth-section">
          <label className="field">
            <span>{config?.entra ? "Or paste a token or personal key" : "Fleet API token"}</span>
            <TextInput
             
              type="password"
              value={token}
              onChange={(event) => {
                setToken(event.target.value);
                setError(null);
              }}
              placeholder="Paste the bearer token"
              autoComplete="off"
            />
          </label>
          {error ? <p className="error small">{error}</p> : null}
          <p className="muted small">Kept only in this tab's session storage.</p>
          <footer className="modal__footer">
            {getApiToken() ? (
              <Button variant="danger" type="button" onClick={disconnect}>
                {identity?.auth_method === "entra_sso" ? "Sign out" : "Disconnect"}
              </Button>
            ) : null}
            <Button type="button" onClick={onClose}>
              Cancel
            </Button>
            <Button variant="primary" type="submit">
              Connect
            </Button>
          </footer>
        </form>
      </div>
    </div>
  );
}

function PersonalKeys() {
  const { can } = usePermissions();
  const [role, setRole] = useState("");
  const [keys, setKeys] = useState<PersonalKey[]>([]);
  const [name, setName] = useState("");
  const [days, setDays] = useState(90);
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function refresh() {
    api
      .personalKeys()
      .then((body) => setKeys(body.keys))
      .catch((err) => setError(String(err?.message ?? err)));
  }

  useEffect(refresh, []);

  async function create(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      const body = await api.createPersonalKey({ name: name.trim() || "key", days, role: role || undefined });
      setCreated(body.key);
      setName("");
      refresh();
    } catch (err) {
      setError(String((err as Error)?.message ?? err));
    }
  }

  async function revoke(id: string) {
    await api.revokePersonalKey(id);
    refresh();
  }

  const live = keys.filter((key) => !key.revoked_at);
  return (
    <section className="auth-section">
      <h3 className="auth-heading">Personal keys</h3>
      <p className="muted small">
        For MCP clients and scripts that cannot sign in through a browser. Send one as{" "}
        <code>Authorization: Bearer &lt;key&gt;</code>; every call is logged under your name.
      </p>
      {created ? (
        <div className="auth-created">
          <p className="small">Copy this key now. It is not shown again.</p>
          <CopyLine command={created} />
        </div>
      ) : null}
      {live.length ? (
        <ul className="auth-keys">
          {live.map((key) => (
            <li key={key.id}>
              <span>
                <strong>{key.name}</strong>
                <span className="muted small">
                  {" "}
                  expires {key.expires_at?.slice(0, 10)}
                  {key.last_used_at ? `, last used ${key.last_used_at.slice(0, 10)}` : ", unused"}
                </span>
              </span>
              <Button variant="danger" size="small" type="button" onClick={() => revoke(key.id)}>
                Revoke
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      <form className="auth-keyform" onSubmit={create}>
        <Select aria-label="Key role" value={role} onChange={event => setRole(event.target.value)}>
          <option value="">My current permissions</option>
          <option value="Reader">Reader</option>
          {can("sources.manage") ? <option value="Contributor">Contributor</option> : null}
          {can("security.manage") ? <option value="Admin">Admin</option> : null}
        </Select>
        <TextInput
         
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="Key name, e.g. claude-code laptop"
          aria-label="Key name"
        />
        <Select
         
          value={days}
          onChange={(event) => setDays(Number(event.target.value))}
          aria-label="Lifetime"
        >
          <option value={30}>30 days</option>
          <option value={90}>90 days</option>
          <option value={365}>1 year</option>
        </Select>
        <Button type="submit">
          Create key
        </Button>
      </form>
      {error ? <p className="error small">{error}</p> : null}
    </section>
  );
}
