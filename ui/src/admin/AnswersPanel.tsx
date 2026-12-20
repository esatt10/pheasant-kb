import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type SettingScope } from "../api/client";
import type { AnswerReuseSettings, EvidenceConflict } from "../api/types";
import { ageText, sideDate, sideName } from "../chat/AnswerExtras";
import { usePermissions } from "../state/permissions";

const REUSE_LABEL: Record<AnswerReuseSettings["mode"], string> = {
  off: "Off: every question is answered anew",
  auto: "On: a repeat that finds the same evidence gets the kept answer",
};

/**
 * Answers: whether a repeated question is served its kept answer, and the
 * disagreements answers found among cited sources. The same operations as MCP
 * `configure_answer_reuse` and `conflicts`, and `/assistant/reuse/settings`
 * and `/conflicts` over HTTP.
 */
export function AnswersPanel({ scope }: { scope?: SettingScope } = {}) {
  return (
    <>
      <ReusePanel scope={scope} />
      <ConflictsPanel />
    </>
  );
}

/** An older server sent a bare count; read either shape, never render the object. */
function keptCounts(stored: unknown): { answers: number; hits: number } {
  if (typeof stored === "number") return { answers: stored, hits: 0 };
  const value = (stored ?? {}) as { answers?: unknown; hits?: unknown };
  return { answers: Number(value.answers) || 0, hits: Number(value.hits) || 0 };
}

/** Answer reuse for the workspace default, or one knowledge base's own. */
function ReusePanel({ scope }: { scope?: SettingScope }) {
  const queryClient = useQueryClient();
  const key = ["answer-reuse", scope?.knowledgeBase ?? null];
  const settings = useQuery({ queryKey: key, queryFn: () => api.answerReuse(scope) });
  const change = useMutation({
    mutationFn: (body: Partial<Pick<AnswerReuseSettings, "mode" | "ttl_seconds">>) =>
      api.configureAnswerReuse(body, scope),
    onSuccess: (data) => {
      queryClient.setQueryData(key, data);
      void queryClient.invalidateQueries({ queryKey: ["answer-reuse"] });
      void queryClient.invalidateQueries({ queryKey: ["setting-scopes"] });
    },
  });
  const clear = useMutation({
    mutationFn: api.clearAnswerReuse,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["answer-reuse"] }),
  });
  if (settings.isLoading) return <p className="muted small">Loading…</p>;
  if (settings.isError)
    return <div className="banner banner--error">{(settings.error as Error).message}</div>;
  const data = settings.data!;
  const kept = keptCounts(data.stored);
  return (
    <section className="section controls-card" aria-labelledby="answer-reuse-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="answer-reuse-title">
          Answer reuse
        </h2>
        <span className={`pill ${data.mode === "off" ? "" : "pill--accent"}`}>
          {data.mode === "off" ? "Off" : "On"}
        </span>
      </div>
      <p className="muted small">
        A question asked again is searched as usual. When the search finds exactly the same
        documents, unchanged, the kept answer is shown with a note and an Ask fresh button, and no
        model is called. Follow-ups, live sources, web research and attached files are always
        answered anew. {kept.answers} {kept.answers === 1 ? "answer" : "answers"} kept, {kept.hits}{" "}
        reused.
      </p>
      {change.isError ? (
        <div className="banner banner--error">{(change.error as Error).message}</div>
      ) : null}
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <legend className="muted small">Default for every answer</legend>
        {data.modes.map((value) => (
          <label key={value} className="small">
            <input
              type="radio"
              name="answer-reuse-mode"
              checked={data.mode === value}
              onChange={() => change.mutate({ mode: value })}
            />{" "}
            {REUSE_LABEL[value]}
          </label>
        ))}
        <label className="small">
          Keep an answer for{" "}
          <select
            value={data.ttl_seconds}
            onChange={(event) => change.mutate({ ttl_seconds: Number(event.target.value) })}
          >
            {[3600, 21600, 86400, 604800, data.ttl_seconds]
              .filter((value, index, all) => all.indexOf(value) === index)
              .sort((a, b) => a - b)
              .map((value) => (
                <option key={value} value={value}>
                  {ageText(value)}
                </option>
              ))}
          </select>
        </label>
      </fieldset>
      <p className="small">
        <button
          type="button"
          className="btn btn--small"
          disabled={clear.isPending || kept.answers === 0}
          onClick={() => clear.mutate()}
          title="Forget every kept answer (an operator admin's)"
        >
          Forget kept answers
        </button>
        {clear.isError ? <span className="muted"> {(clear.error as Error).message}</span> : null}
      </p>
    </section>
  );
}

function ConflictsPanel() {
  const queryClient = useQueryClient();
  const { can } = usePermissions();
  const [status, setStatus] = useState<"open" | "resolved" | "all">("open");
  const page = useQuery({
    queryKey: ["conflicts", status],
    queryFn: () => api.conflicts({ status, limit: 50 }),
  });
  const resolve = useMutation({
    mutationFn: ({ id, action, side }: { id: string; action: "prefer" | "archive" | "dismiss"; side?: "a" | "b" }) =>
      api.resolveConflict(id, { action, side }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["conflicts"] }),
  });
  const mayResolve = can("artifacts.manage");
  return (
    <section className="section controls-card" aria-labelledby="conflicts-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="conflicts-title">
          Sources that disagree
        </h2>
        <select value={status} onChange={(event) => setStatus(event.target.value as typeof status)}>
          <option value="open">Open</option>
          <option value="resolved">Resolved</option>
          <option value="all">All</option>
        </select>
      </div>
      <p className="muted small">
        Pairs of cited documents an answer found disagreeing. Prefer one side to rank it first for
        that claim, remove the outdated document, or dismiss a pair that does not really disagree.
      </p>
      {page.isLoading ? <p className="muted small">Loading…</p> : null}
      {page.isError ? <div className="banner banner--error">{(page.error as Error).message}</div> : null}
      {resolve.isError ? (
        <div className="banner banner--error">{(resolve.error as Error).message}</div>
      ) : null}
      {page.data && !page.data.conflicts.length ? (
        <p className="muted small">Nothing {status === "all" ? "" : status} yet.</p>
      ) : null}
      {page.data?.conflicts.map((conflict) => (
        <ConflictRow
          key={conflict.id}
          conflict={conflict}
          busy={resolve.isPending}
          mayResolve={mayResolve}
          onResolve={(action, side) => resolve.mutate({ id: conflict.id, action, side })}
        />
      ))}
    </section>
  );
}

function ConflictRow({
  conflict,
  busy,
  mayResolve,
  onResolve,
}: {
  conflict: EvidenceConflict;
  busy: boolean;
  mayResolve: boolean;
  onResolve: (action: "prefer" | "archive" | "dismiss", side?: "a" | "b") => void;
}) {
  return (
    <div className="msg__conflict">
      <p className="small">
        <strong>{conflict.label}</strong>
        {conflict.claim ? `: ${conflict.claim}` : ""}
      </p>
      <ul className="msg__conflict-sides small">
        {(["a", "b"] as const).map((key) => (
          <li key={key}>
            {conflict[key].source ? `${conflict[key].source} · ` : ""}
            {sideName(conflict[key])}
            {conflict[key].modified_at || conflict[key].indexed_at ? `, ${sideDate(conflict[key])}` : ""}
            {conflict[key].quote ? (
              <>
                {" "}
                <q className="muted">{conflict[key].quote}</q>
              </>
            ) : null}
            {mayResolve && conflict.status === "open" ? (
              <>
                {" "}
                <button type="button" className="btn btn--small" disabled={busy} onClick={() => onResolve("prefer", key)}>
                  Prefer
                </button>{" "}
                <button type="button" className="btn btn--small" disabled={busy} onClick={() => onResolve("archive", key)}>
                  Remove
                </button>
              </>
            ) : null}
          </li>
        ))}
      </ul>
      {conflict.resolution ? (
        <p className="muted small">
          {conflict.resolution.action}
          {conflict.resolution.side ? ` ${conflict.resolution.side.toUpperCase()}` : ""}
          {conflict.resolution.by ? ` by ${conflict.resolution.by}` : ""}
        </p>
      ) : mayResolve ? (
        <button type="button" className="btn btn--small" disabled={busy} onClick={() => onResolve("dismiss")}>
          Not a disagreement
        </button>
      ) : null}
    </div>
  );
}
