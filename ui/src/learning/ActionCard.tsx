import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ApiError, request } from "../api/client";
import { Button, serviceErrorMessage } from "../components/form";
import "./learning.css";

export interface ActionPart {
  type: "action";
  action: Record<string, unknown>;
  title: string;
  rows: { label: string; value: string }[];
  warnings: string[];
  danger: boolean;
  confirm: string;
  code: string | null;
  said?: string;
}

export interface ActionDone {
  says: string;
  undo?: string;
  open?: string;
}

export function ActionCard({ part, onDone, onClose, onSay }: {
  part: ActionPart;
  onDone: (done: ActionDone) => void;
  onClose: () => void;
  onSay: (text: string) => void;
}) {
  const client = useQueryClient();
  const run = useMutation({
    mutationFn: () =>
      request<ActionDone>("/agent/actions", { method: "POST", body: JSON.stringify({ action: part.action, code: part.code }) }),
    onSuccess: (done) => {
      void client.invalidateQueries();
      onDone(done);
    },
  });
  const changed = run.error instanceof ApiError && run.error.code === "ACTION_CHANGED";
  return (
    <section className={`fixcard${part.danger ? " fixcard--danger" : ""}`} aria-label={part.title}>
      <h2>{part.title}</h2>
      {part.rows.length ? (
        <dl className="fixcard__rows">
          {part.rows.map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}
        </dl>
      ) : null}
      {part.warnings.map((warning) => <p key={warning} className="fixcard__warning">{warning}</p>)}
      {run.isError ? <p className="error" role="alert">{serviceErrorMessage(run.error)}</p> : null}
      <div className="fixcard__actions">
        {changed && part.said ? (
          <Button variant="primary" onClick={() => onSay(part.said!)}>Check again</Button>
        ) : (
          <Button variant={part.danger ? "danger" : "primary"} pending={run.isPending} disabled={!part.code} onClick={() => run.mutate()}>{part.confirm}</Button>
        )}
        <Button onClick={onClose}>Cancel</Button>
      </div>
    </section>
  );
}
