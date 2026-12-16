import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";

type Scope = { id: string; revision: number };
type Preview = { plan_id: string; apply_body: Record<string, unknown>; token: string; documents: Record<string, unknown[]> };

/** Private, explicitly selected compositions; native graph and Ask keep their scope. */
export function PrivateCompositions() {
  const [scopes, setScopes] = useState<Scope[] | null>(null);
  const bases = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const [name, setName] = useState("");
  const [first, setFirst] = useState("");
  const [second, setSecond] = useState("");
  const [selected, setSelected] = useState("");
  const [target, setTarget] = useState("");
  const [source, setSource] = useState("");
  const [folder, setFolder] = useState("");
  const [move, setMove] = useState(false);
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [operation, setOperation] = useState("");
  const [result, setResult] = useState<unknown>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = async () => setScopes((await request<{ scopes: Scope[] }>("/scopes")).scopes);
  useEffect(() => {
    // A 404, or a refusal to bind a verified person, leaves the pilot hidden.
    void refresh().catch(() => {});
  }, []);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError(e instanceof Error ? e.message : "Request failed"); }
    finally { setBusy(false); }
  };
  const post = <T,>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
  const key = () => crypto.randomUUID();
  const revision = scopes?.find((scope) => scope.id === selected)?.revision ?? 0;
  if (!scopes) return null;
  return <details className="pane__body pane__body--pad">
    <summary>Private compositions (pilot)</summary>
    <p className="muted small">A composition is private to your verified identity. Native Ask keeps its current knowledge base.</p>
    {error && <div role="alert" className="banner banner--error">{error}</div>}
    <label>Name <input value={name} onChange={(e) => setName(e.target.value)} /></label>
    <label>First knowledge base <select value={first} onChange={(e) => setFirst(e.target.value)}><option value="">Select</option>{bases.data?.knowledge_bases.filter((b) => b.lifecycle === "active" || b.kind === "configured").map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
    <label>Second knowledge base <select value={second} onChange={(e) => setSecond(e.target.value)}><option value="">Select</option>{bases.data?.knowledge_bases.filter((b) => b.lifecycle === "active" || b.kind === "configured").map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
    <button disabled={busy || !name || !first || !second || first === second} onClick={() => void run(async () => setPreview(await post<Preview>("/scope-plans/union", { id: name, origins: [first, second], expected: 0, idempotency_key: key() })))}>Preview composition</button>
    <label>Saved composition <select value={selected} onChange={(e) => { setSelected(e.target.value); setResult(null); }}><option value="">Select</option>{scopes.map((s) => <option key={s.id} value={s.id}>{s.id}</option>)}</select></label>
    <button disabled={busy || !selected} onClick={() => void run(async () => setResult(await request(`/scopes/${encodeURIComponent(selected)}/explain`)))}>Inspect paths</button>
    <label>New composition <input value={target} onChange={(e) => setTarget(e.target.value)} /></label>
    <label>Source <input value={source} onChange={(e) => setSource(e.target.value)} /></label>
    <label>Folder <input value={folder} onChange={(e) => setFolder(e.target.value)} /></label>
    <label><input type="checkbox" checked={move} onChange={(e) => setMove(e.target.checked)} /> Move folder instead of overlap</label>
    <button disabled={busy || !selected || !target || !source || !folder} onClick={() => void run(async () => setPreview(await post<Preview>("/scope-plans/split", { id: selected, target_id: target, source, folder, move, expected: revision, target_expected: 0, idempotency_key: key() })))}>Preview split</button>
    {preview && <div><p>Eligible documents: {Object.entries(preview.documents).map(([id, docs]) => `${id}: ${docs.length}`).join(", ")}</p><button disabled={busy} onClick={() => void run(async () => { const applied = await post<{ operation_id: string }>(`/scope-plans/${encodeURIComponent(preview.plan_id)}/apply`, { ...preview.apply_body, preview_token: preview.token }); setOperation(applied.operation_id); setPreview(null); await refresh(); })}>Save preview</button></div>}
    <button disabled={busy || !operation} onClick={() => void run(async () => { await post(`/scope-operations/${encodeURIComponent(operation)}/undo`, { idempotency_key: key() }); setOperation(""); await refresh(); })}>Undo last save</button>
    <label>Search composition <input value={query} onChange={(e) => setQuery(e.target.value)} /></label>
    <button disabled={busy || !selected || !query} onClick={() => void run(async () => setResult(await post("/compositions/search", { composition_v1: true, composition_id: selected, query, limit: 10 })))}>Search</button>
    <button disabled={busy || !selected || !query} onClick={() => void run(async () => setResult(await post("/compositions/ask", { composition_v1: true, composition_id: selected, question: query, limit: 3 })))}>Ask this composition</button>
    <p className="muted small">Search uses reduced lexical coverage.</p>
    {result != null && <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(result, null, 2)}</pre>}
  </details>;
}
