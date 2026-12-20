import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getActiveKnowledgeBase, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { usePermissions } from "../state/permissions";
import { Button, Checkbox, Select, TextInput } from "../components/form";

type Citation = { id: string; source: string; path: string; sha256: string };
type Mention = { id: string; label: string; citations: Citation[] };
type Entity = { id: string; mentions: Mention[]; related: { id: string; label: string; documents: number }[] };
type Detail = { knowledge_base: string; revision: number; entity: Entity; history: { operation_id: string; actor: string; reason: string; revision: number; action: string }[]; limitation: string };
type Plan = { operation_id: string; preview_token: string; source: Entity; target: Entity | null; target_entity_id: string; mention_ids: string[]; reason: string };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const post = <T,>(path: string, body: object) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body) });

export function PilotEntityDetail({ entityId }: { entityId: string }) {
  const bases = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const { can } = usePermissions();
  const [kb, setKb] = useState("");
  const [detail, setDetail] = useState<Detail | null>(null);
  const [kind, setKind] = useState<"merge" | "split">("merge");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [lastOperation, setLastOperation] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    if (!kb && bases.data) setKb(getActiveKnowledgeBase() || bases.data.configured);
  }, [bases.data, kb]);
  useEffect(() => {
    const changed = () => { setDetail(null); setPlan(null); setSelected([]); setReason(""); setTarget(""); setLastOperation(""); setGeneration((n) => n + 1); };
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => window.removeEventListener("pheasant:local-auth-changed", changed);
  }, []);
  useEffect(() => {
    setDetail(null); setPlan(null); setSelected([]); setLastOperation(""); setError("");
    if (!kb) return;
    const controller = new AbortController();
    void request<Detail>(`/pilot/entities/${encodeURIComponent(entityId)}?${new URLSearchParams({ knowledge_base: kb })}`, { ...unbound, signal: controller.signal })
      .then(setDetail).catch(() => {});
    return () => controller.abort();
  }, [entityId, kb, generation]);
  const reload = async () => setDetail(await request<Detail>(`/pilot/entities/${encodeURIComponent(entityId)}?${new URLSearchParams({ knowledge_base: kb })}`, unbound));
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await work(); } catch (e) { setError(e instanceof Error ? e.message : "Request failed"); try { await reload(); } catch { setDetail(null); setPlan(null); } }
    finally { setBusy(false); }
  };
  if (!detail) return null;
  return <details className="pane__body pane__body--pad">
    <summary>Scoped entity detail (pilot)</summary>
    <label>Knowledge base <Select plain value={kb} onChange={(e) => setKb(e.target.value)}>{bases.data?.knowledge_bases.filter((b) => b.kind === "configured" || b.lifecycle === "active").map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</Select></label>
    <p className="muted small">{detail.limitation}</p>
    {error && <div role="alert" className="banner banner--error">{error}</div>}
    <p>Entity: {detail.entity.id} · overlay revision {detail.revision}</p>
    {detail.entity.mentions.map((mention) => <div key={mention.id}>
      <label><Checkbox checked={selected.includes(mention.id)} onChange={(e) => { setSelected((ids) => e.target.checked ? [...ids, mention.id] : ids.filter((id) => id !== mention.id)); setPlan(null); }} /> {mention.label || mention.id}</label>
      {mention.citations.map((c) => <p className="muted small" key={c.id}>{c.source} / {c.path}</p>)}
    </div>)}
    <h4>Related</h4>{detail.entity.related.map((item) => <p key={item.id}>{item.label || item.id} · {item.documents} documents</p>)}
    <h4>History</h4>{detail.history.map((item) => <p key={`${item.operation_id}-${item.revision}`}>Revision {item.revision} · {item.action} · {item.actor}: {item.reason}</p>)}
    {can("sources.manage") && <section>
      <p className="muted small">Corrections affect only this knowledge base's pilot overlay; the native index is unchanged.</p>
      <label>Correction <Select plain value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); setPlan(null); }}><option value="merge">Merge into entity</option><option value="split">Split selected mentions</option></Select></label>
      {kind === "merge" && <label>Target entity ID <TextInput plain value={target} onChange={(e) => { setTarget(e.target.value); setPlan(null); }} /></label>}
      <label>Reason <TextInput plain value={reason} onChange={(e) => { setReason(e.target.value); setPlan(null); }} /></label>
      <Button variant="plain" disabled={busy || !reason.trim() || (kind === "merge" ? !target.trim() : !selected.length || selected.length >= detail.entity.mentions.length)} onClick={() => void run(async () => setPlan(await post<Plan>("/pilot/entity-plans", { knowledge_base: kb, kind, entity_id: entityId, target_entity_id: kind === "merge" ? target.trim() : null, mention_ids: kind === "split" ? selected : [], reason: reason.trim(), expected_revision: detail.revision, idempotency_key: crypto.randomUUID() })))}>Review correction</Button>
      {plan && <div><p>Move {plan.mention_ids.length} mentions from {plan.source.id} to {plan.target_entity_id}. Reason: {plan.reason}</p><ul>{plan.source.mentions.filter((m) => plan.mention_ids.includes(m.id)).map((m) => <li key={m.id}>{m.label || m.id}{m.citations.map((c) => <span key={c.id}> · {c.source} / {c.path}</span>)}</li>)}</ul><Button variant="plain" disabled={busy} onClick={() => void run(async () => { const result = await post<{ operation_id: string }>(`/pilot/entity-plans/${encodeURIComponent(plan.operation_id)}/apply`, { knowledge_base: kb, preview_token: plan.preview_token }); setLastOperation(result.operation_id); setPlan(null); await reload(); })}>Apply reviewed correction</Button></div>}
      {lastOperation && <Button variant="plain" disabled={busy || !reason.trim()} onClick={() => void run(async () => { await post(`/pilot/entity-operations/${encodeURIComponent(lastOperation)}/undo`, { knowledge_base: kb, expected_revision: detail.revision, reason: reason.trim() }); setLastOperation(""); await reload(); })}>Undo last correction</Button>}
    </section>}
  </details>;
}
