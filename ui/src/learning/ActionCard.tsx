import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiError, inBase, request } from "../api/client";
import { useAim } from "../agent/aim";
import { Button, serviceErrorMessage } from "../components/form";
import type { Part } from "../agent/talkModel";
import "../session/session.css";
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
  then?: Record<string, unknown>[];
  then_says?: string[];
  approval?: string;
  total?: number;
  items?: { address: string; title?: string; why?: string; already_in?: string }[];
}

export interface ActionDone {
  says: string;
  step?: string;
  can_undo?: boolean;
  left?: number;
  undo?: string;
  open?: string;
  parts?: Part[];
}

export function ActionCard({ part, onDone, onClose, onSay }: {
  part: ActionPart;
  onDone: (done: ActionDone) => void;
  onClose: () => void;
  onSay: (text: string) => void;
}) {
  const client = useQueryClient();
  const { scope, knowledgeBase, session } = useAim();
  const run = useMutation({
    mutationFn: (everything: boolean) =>
      inBase(scope === "workspace" ? "" : undefined, () =>
        request<ActionDone>("/agent/actions", {
          method: "POST",
          body: JSON.stringify({ action: part.action, code: part.code, then: part.then, everything, scope, conversation_id: session, knowledge_base: knowledgeBase || undefined }),
        }),
      ),
    onSuccess: (done) => {
      void client.invalidateQueries();
      if (!done.left) onDone(done);
    },
  });
  const changed = run.error instanceof ApiError && run.error.code === "ACTION_CHANGED";
  const later = part.then_says ?? [];
  return (
    <section className={`fixcard${part.danger ? " fixcard--danger" : ""}`} aria-label={part.title}>
      <h2>{part.title}</h2>
      {part.rows.length ? (
        <dl className="fixcard__rows">
          {part.rows.map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}
        </dl>
      ) : null}
      {part.items?.length ? (
        <ol className="fixcard__items">
          {part.items.map((item) => (
            <li key={item.address}>
              {item.title ? <strong>{item.title}</strong> : null}
              <span>{item.address}</span>
              {item.why ? <span className="muted">{item.why}</span> : null}
              {item.already_in ? <span className="muted small">Already in {item.already_in}</span> : null}
            </li>
          ))}
        </ol>
      ) : null}
      {part.approval && part.total && part.total > (part.items?.length ?? 0) ? (
        <p><Link to={`/agent?approval=${encodeURIComponent(part.approval)}`}>See all {part.total.toLocaleString("en-US")}</Link></p>
      ) : null}
      {part.warnings.map((warning) => <p key={warning} className="fixcard__warning">{warning}</p>)}
      {later.length ? (
        <div className="fixcard__then">
          <p>Then:</p>
          <ol start={2}>{later.map((said) => <li key={said}>{said}</li>)}</ol>
          <p className="muted small">“Do all” stops and asks before a step that removes something or can cost money.</p>
        </div>
      ) : null}
      {run.data?.left ? <p role="status">{run.data.says}</p> : null}
      {run.isError ? <p className="error" role="alert">{serviceErrorMessage(run.error)}</p> : null}
      <div className="fixcard__actions">
        {changed && part.said ? (
          <Button variant="primary" onClick={() => onSay(part.said!)}>Check again</Button>
        ) : (
          <Button variant={part.danger ? "danger" : "primary"} pending={run.isPending} disabled={!part.code} onClick={() => run.mutate(false)}>{run.data?.left ? `Delete the next part (${run.data.left} left)` : part.confirm}</Button>
        )}
        {later.length && !changed ? <Button pending={run.isPending} disabled={!part.code} onClick={() => run.mutate(true)}>Do all {later.length + 1}</Button> : null}
        <Button onClick={onClose}>Cancel</Button>
      </div>
    </section>
  );
}
