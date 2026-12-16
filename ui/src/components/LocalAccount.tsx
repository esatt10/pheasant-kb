import { useEffect, useState } from "react";
import { apiBase, requestHeaders } from "../api/client";

type Config = { enabled: boolean; enrolled: boolean };

/** Optional local identity. Passwords and bootstrap values live only in this form. */
export function LocalAccount() {
  const [config, setConfig] = useState<Config | null>(null);
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [bootstrap, setBootstrap] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [principal, setPrincipal] = useState("");
  const refresh = async () => {
    const response = await fetch(`${apiBase()}/auth/local/config`, { headers: requestHeaders() });
    if (!response.ok) throw new Error("Local sign-in is unavailable");
    const local = await response.json() as Config;
    setConfig(local);
    if (!local.enabled) return;
    const identity = await fetch(`${apiBase()}/auth/me`, { headers: requestHeaders() });
    if (identity.ok) {
      const info = await identity.json() as { principal?: string };
      setPrincipal(info.principal?.startsWith("local:") ? info.principal : "");
    } else setPrincipal("");
  };
  useEffect(() => { void refresh().catch(() => {}); }, []);
  const close = () => { setOpen(false); setPassword(""); setBootstrap(""); setError(""); };
  const action = async (path: string, body?: object) => {
    setBusy(true); setError("");
    try {
      const response = await fetch(`${apiBase()}${path}`, { method: "POST", headers: requestHeaders(), body: body ? JSON.stringify(body) : undefined });
      if (!response.ok) throw new Error("Could not complete local sign-in. Check your details and try again.");
      setPassword(""); setBootstrap("");
      await refresh();
      window.dispatchEvent(new Event("pheasant:local-auth-changed"));
      setOpen(false);
    } catch (e) { setError(e instanceof Error ? e.message : "Request failed"); }
    finally { setBusy(false); }
  };
  if (!config?.enabled) return null;
  return <>
    <button type="button" className="btn btn--small" onClick={() => setOpen(true)}>Local account</button>
    {open && <div className="modal-scrim" onClick={close}><div className="modal modal--narrow" onClick={(event) => event.stopPropagation()}>
      <header className="modal__header"><h2>Local account</h2><button type="button" className="btn btn--ghost btn--icon" onClick={close} aria-label="Close">✕</button></header>
      <p className="muted small">A personal local session gives access to private compositions. Your existing API connection stays available.</p>
      {principal && <p className="small">Signed in as <strong>{principal}</strong></p>}
      <form className="auth-section" autoComplete="off" onSubmit={(event) => { event.preventDefault(); void action(config.enrolled ? "/auth/local/login" : "/auth/local/enroll", config.enrolled ? { password } : { bootstrap, password }); }}>
        {!config.enrolled && <label className="field"><span>One-time enrollment value</span><input className="text-input" type="password" autoComplete="off" value={bootstrap} onChange={(event) => setBootstrap(event.target.value)} required /></label>}
        <label className="field"><span>Password</span><input className="text-input" type="password" autoComplete="off" value={password} onChange={(event) => setPassword(event.target.value)} required /></label>
        {error && <p role="alert" className="error small">{error}</p>}
        <footer className="modal__footer"><button className="btn" type="button" onClick={() => void action("/auth/logout")} disabled={busy}>Sign out of local account</button><button className="btn btn--primary" type="submit" disabled={busy}>{config.enrolled ? "Sign in" : "Enroll"}</button></footer>
      </form>
    </div></div>}
  </>;
}
