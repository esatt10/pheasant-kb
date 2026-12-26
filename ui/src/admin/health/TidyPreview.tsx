import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import type { UpkeepPreview, UpkeepRun } from "../../api/types";
import { Button } from "../../components/form";
import { gigabytes, runLabel } from "./model";

export function TidyPreview({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [fresh, setFresh] = useState<UpkeepPreview | null>(null);
  const look = useQuery({ queryKey: ["upkeep-preview"], queryFn: api.previewUpkeep, staleTime: Infinity, gcTime: 0, retry: false });
  const shown = fresh ?? look.data;
  const run = useMutation<UpkeepRun, Error, string>({
    mutationFn: (id) => api.applyUpkeep(id),
    onSuccess: (result) => {
      if (result.changed) setFresh(result as unknown as UpkeepPreview);
      else onDone();
    },
  });
  if (look.isLoading) return <p className="muted small" role="status">Looking at what could go…</p>;
  if (!shown) return (
    <section className="hl">
      <p className="error small" role="alert">{look.error?.message ?? "The preview did not load."}</p>
      <div className="hl-actions"><Button onClick={() => void look.refetch()}>Try again</Button><Button variant="ghost" onClick={onClose}>Back to Health</Button></div>
    </section>
  );
  const done = run.data && !run.data.changed ? run.data : null;
  if (done) return (
    <section className="hl" aria-label="Tidy">
      <h3 className="hl-title">{done.applied ? "Done" : "Started"}</h3>
      <p role="status">
        {done.applied
          ? `Freed ${gigabytes(done.freed_bytes)}${done.held ? ` and set ${gigabytes(done.held_bytes)} aside for ${shown.hold_days} days` : ""}. Every step is in the record.`
          : "The tidy is waiting for its turn. Health shows when it is finished."}
      </p>
      <div className="hl-actions"><Button variant="primary" onClick={onClose}>Back to Health</Button></div>
    </section>
  );
  const nothing = !shown.goes_now.length && !shown.to_hold.length;
  return (
    <section className="hl" aria-label="Preview a tidy">
      <header className="hl-head"><h3 className="hl-title">Preview a tidy</h3><span className="muted small">Nothing has changed yet</span></header>
      <p role="status">{shown.message}</p>
      {shown.goes_now.length ? (
        <section className="hl-section">
          <h4 className="hl-subtitle">Goes now · {gigabytes(shown.frees_now_bytes)}</h4>
          <ul className="hl-rows">
            {shown.goes_now.map((entry) => (
              <li key={entry.id} className="hl-row">
                <span className="hl-row__name">{entry.label}</span>
                <span className="hl-row__value">{gigabytes(entry.bytes)}</span>
                <span className="hl-row__note muted small">{entry.count.toLocaleString()} · {entry.reason}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {shown.to_hold.length ? (
        <section className="hl-section">
          <h4 className="hl-subtitle">Held for {shown.hold_days} days · {gigabytes(shown.holds_bytes)} · can be restored</h4>
          <ul className="hl-rows">
            {shown.to_hold.slice(0, 50).map((item) => (
              <li key={item.id} className="hl-row">
                <span className="hl-row__name">{item.label}</span>
                <span className="hl-row__value">{gigabytes(item.bytes)}</span>
                <span className="hl-row__note muted small">{item.reason}</span>
              </li>
            ))}
          </ul>
          {shown.to_hold.length > 50 ? <p className="muted small">And {shown.to_hold.length - 50} more.</p> : null}
        </section>
      ) : null}
      {shown.your_call.length ? (
        <section className="hl-section">
          <h4 className="hl-subtitle">Your call · not included</h4>
          <ul className="hl-rows">
            {shown.your_call.map((entry) => (
              <li key={entry.knowledge_base} className="hl-row">
                <span className="hl-row__name">{entry.knowledge_base}</span>
                <span className="hl-row__value">{gigabytes(entry.bytes)}</span>
                <span className="hl-row__note muted small">{entry.documents.toLocaleString()} documents. You could archive it, which can be undone.</span>
              </li>
            ))}
          </ul>
          <Link className="small" to="/admin?tab=fleet">Open knowledge bases</Link>
        </section>
      ) : null}
      {shown.problems.length ? <p className="muted small">Not looked at this time: {shown.problems.map((entry) => entry.label).join(", ")}.</p> : null}
      {run.error ? <p className="error small" role="alert">{run.error.message}</p> : null}
      <div className="hl-actions">
        {nothing ? null : (
          <Button variant="primary" pending={run.isPending} disabled={run.isPending} onClick={() => run.mutate(shown.id)}>
            {run.isPending ? "Tidying…" : runLabel(shown.frees_now_bytes, shown.holds_bytes, shown.hold_days)}
          </Button>
        )}
        <Button variant="ghost" onClick={onClose}>{nothing ? "Back to Health" : "Cancel"}</Button>
      </div>
    </section>
  );
}
