import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, request } from "../api/client";
import { Button, Checkbox, TextInput } from "../components/form";
import { WikiLink } from "../wiki/WikiLink";

export function EntityCard({
  id,
  onOpenFile,
  onClose,
}: {
  id: string;
  onOpenFile?: (source: string, path: string) => void;
  onClose?: () => void;
}) {
  const card = useQuery({
    queryKey: ["entity", id],
    queryFn: () => api.entity({ id }),
    retry: false,
  });
  return (
    <section className="entity-card" aria-label="Entity" data-entity={id}>
      <div className="entity-card__head">
        <span className="entity-card__title">
          {card.data ? card.data.entity.label : card.isLoading ? "Loading…" : "Entity"}
        </span>
        {onClose ? (
          <Button variant="icon" size="small" className="btn--quiet" aria-label="Close entity" onClick={onClose}>
            ✕
          </Button>
        ) : null}
      </div>
      {card.error ? (
        <p className="muted small">
          {card.error instanceof ApiError && card.error.status === 404
            ? "Nothing about this entity that you can see."
            : (card.error as Error).message}
        </p>
      ) : null}
      {card.data?.wiki ? <WikiLink page={card.data.wiki} /> : null}
      {card.data ? <Body card={card.data} onOpenFile={onOpenFile} /> : null}
      {card.data ? <EntityAuditEditor entityId={id} onUpdated={() => void card.refetch()} /> : null}
    </section>
  );
}

type EntityAuditDetail = {
  revision: number;
  entity: { id: string; mentions: { id: string; label: string }[] };
  history: { operation_id: string; actor: string; reason: string; revision: number; action: string; created_at: string }[];
};

function EntityAuditEditor({ entityId, onUpdated }: { entityId: string; onUpdated: () => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"merge" | "split">("merge");
  const [targetId, setTargetId] = useState("");
  const [selectedMentions, setSelectedMentions] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [plan, setPlan] = useState<{ operation_id: string; preview_token: string; mention_ids: string[]; target_entity_id: string } | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const detail = useQuery<EntityAuditDetail>({
    queryKey: ["entity-detail", entityId],
    queryFn: () => request<EntityAuditDetail>(`/entities/${encodeURIComponent(entityId)}/detail`),
    enabled: open,
    retry: false,
  });

  const runPreview = async () => {
    if (!detail.data) return;
    setBusy(true); setErr(""); setPlan(null);
    try {
      const body = {
        kind: mode,
        entity_id: detail.data.entity.id,
        target_entity_id: mode === "merge" ? targetId.trim() : null,
        mention_ids: mode === "split" ? selectedMentions : [],
        reason: reason.trim(),
        expected_revision: detail.data.revision,
        idempotency_key: crypto.randomUUID(),
      };
      const res = await request<NonNullable<typeof plan>>("/entities/plans", { method: "POST", body: JSON.stringify(body) });
      setPlan(res);
    } catch (e) { setErr(e instanceof Error ? e.message : "Preview failed"); }
    finally { setBusy(false); }
  };

  const applyPlan = async () => {
    if (!plan) return;
    setBusy(true); setErr("");
    try {
      await request(`/entities/plans/${encodeURIComponent(plan.operation_id)}/apply`, {
        method: "POST",
        body: JSON.stringify({ preview_token: plan.preview_token }),
      });
      setPlan(null); setReason(""); setTargetId(""); setSelectedMentions([]);
      await qc.invalidateQueries({ queryKey: ["entity-detail", entityId] });
      onUpdated();
    } catch (e) { setErr(e instanceof Error ? e.message : "Apply failed"); }
    finally { setBusy(false); }
  };

  const undoOp = async (operationId: string) => {
    if (!detail.data) return;
    setBusy(true); setErr("");
    try {
      await request(`/entities/operations/${encodeURIComponent(operationId)}/undo`, {
        method: "POST",
        body: JSON.stringify({ expected_revision: detail.data.revision, reason: "Undo from entity card" }),
      });
      await qc.invalidateQueries({ queryKey: ["entity-detail", entityId] });
      onUpdated();
    } catch (e) { setErr(e instanceof Error ? e.message : "Undo failed"); }
    finally { setBusy(false); }
  };

  return (
    <details className="entity-card__editor" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="small">Edit &amp; audit entity</summary>
      {err ? <p className="error small" role="alert">{err}</p> : null}
      {detail.error ? <p className="muted small">{(detail.error as Error).message}</p> : null}
      {detail.data ? (
        <div className="small">
          <p className="muted">Overlay revision {detail.data.revision}</p>
          <div className="button-row">
            <Button variant="plain" className={`btn btn--small${mode === "merge" ? " btn--primary" : ""}`} onClick={() => { setMode("merge"); setPlan(null); }}>Merge</Button>
            <Button variant="plain" className={`btn btn--small${mode === "split" ? " btn--primary" : ""}`} onClick={() => { setMode("split"); setPlan(null); }}>Split</Button>
          </div>
          {mode === "merge" ? (
            <label className="field"><span>Target entity ID</span><TextInput className="text-input" value={targetId} onChange={(e) => setTargetId(e.target.value)} placeholder="canonical_entity:..." /></label>
          ) : (
            <div className="chip-row">
              {detail.data.entity.mentions.map((m) => (
                <label key={m.id} className="chip">
                  <Checkbox checked={selectedMentions.includes(m.id)} onChange={(e) => setSelectedMentions((prev) => e.target.checked ? [...prev, m.id] : prev.filter((x) => x !== m.id))} /> {m.label || m.id}
                </label>
              ))}
            </div>
          )}
          <label className="field"><span>Reason</span><TextInput className="text-input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why merge or split?" /></label>
          <Button size="small" disabled={busy || !reason.trim() || (mode === "merge" ? !targetId.trim() : !selectedMentions.length)} onClick={() => void runPreview()}>Preview edit</Button>
          {plan ? (
            <div className="banner">
              <p>Move {plan.mention_ids.length} mention(s) → {plan.target_entity_id}</p>
              <Button variant="primary" size="small" disabled={busy} onClick={() => void applyPlan()}>Apply</Button>{" "}
              <Button size="small" onClick={() => setPlan(null)}>Cancel</Button>
            </div>
          ) : null}
          {detail.data.history.length ? (
            <ul>
              {detail.data.history.slice(0, 5).map((h, i) => (
                <li key={h.operation_id + h.revision}>
                  r{h.revision} {h.action}: {h.reason}{" "}
                  {i === 0 && h.action === "apply" ? <Button variant="ghost" size="small" disabled={busy} onClick={() => void undoOp(h.operation_id)}>Undo</Button> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </details>
  );
}

function Body({
  card,
  onOpenFile,
}: {
  card: NonNullable<Awaited<ReturnType<typeof api.entity>>>;
  onOpenFile?: (source: string, path: string) => void;
}) {
  const { entity, documents } = card;
  const others = entity.aliases.items.filter((alias) => alias !== entity.label);
  return (
    <>
      <p className="muted small entity-card__meta">
        {entity.type ? `${entity.type} · ` : ""}
        {entity.mentions} spelling{entity.mentions === 1 ? "" : "s"} across {documents.total} document
        {documents.total === 1 ? "" : "s"}
        {entity.sources.length ? ` in ${entity.sources.map((s) => s.source).join(", ")}` : ""}
        {entity.catching_up.length ? (
          <span className="state-chip state-chip--busy entity-card__chip" title="Links from these sources are still being drawn">
            catching up
          </span>
        ) : null}
      </p>
      {others.length ? (
        <div className="chip-row entity-card__aliases" aria-label="Also written as">
          {others.map((alias) => (
            <span key={alias} className="chip chip--mono">
              {alias}
            </span>
          ))}
          {entity.aliases.total > entity.aliases.items.length ? (
            <span className="muted small">+{entity.aliases.total - entity.aliases.items.length}</span>
          ) : null}
        </div>
      ) : null}
      {entity.related?.length ? (
        <div className="small">
          Mentioned together
          <ul>
            {entity.related.map((item) => (
              <li key={item.id}>
                {item.label} · {item.documents} document{item.documents === 1 ? "" : "s"}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <ul className="entity-card__docs">
        {documents.items.map((doc) => (
          <li key={doc.id}>
            {onOpenFile ? (
              <Button variant="plain" className="link-button small" onClick={() => onOpenFile(doc.source, doc.path)}>
                {doc.path}
              </Button>
            ) : (
              <span className="small">{doc.path}</span>
            )}
            <span className="muted small"> · {doc.source}</span>
          </li>
        ))}
      </ul>
      {documents.total > documents.items.length ? (
        <p className="muted small">{documents.total - documents.items.length} more documents.</p>
      ) : null}
    </>
  );
}

export function EntityChips({
  entities,
  onPick,
}: {
  entities: { id: string; label: string }[];
  onPick: (id: string) => void;
}) {
  if (!entities.length) return null;
  return (
    <div className="chip-row entity-chips" aria-label="Entities mentioned">
      {entities.map((entity) => (
        <Button variant="plain" key={entity.id} className="chip" onClick={() => onPick(entity.id)} title={entity.id}>
          {entity.label}
        </Button>
      ))}
    </div>
  );
}
