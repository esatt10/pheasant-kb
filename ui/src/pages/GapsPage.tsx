import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { GapStatus, KnowledgeGap, KnowledgeGapDetail } from "../api/types";
import { usePermissions } from "../state/permissions";
import "./gaps.css";

/**
 * The knowledge gaps queue: questions people keep asking that the knowledge
 * base does not answer, grouped, counted and given a likely cause.
 *
 * Everything here is the same service an agent reaches over MCP
 * (`list_gaps`, `describe_gap`, `update_gap`, `recheck_gap`), so what a
 * person sees and what an agent sees cannot drift. A gap closes only when a
 * re-ask finds a document that answers it, never because someone said so.
 */

const STATUS_LABEL: Record<GapStatus | "working", string> = {
  working: "Open work",
  open: "Open",
  assigned: "Assigned",
  fix_applied: "Fix applied",
  closed: "Closed",
  rejected: "Won't fix",
};

export const CAUSE_LABEL: Record<string, string> = {
  pending: "Not explained yet",
  missing: "No document covers it",
  not_visible: "Covered, but not visible to the asker",
  unreadable: "The covering file could not be read",
  vocabulary: "Different words for the same thing",
  weak_answer: "Found, but the answer was weak",
};

const CAUSE_HINT: Record<string, string> = {
  missing: "Add a source, or write a record that answers it.",
  not_visible: "Check who may read the document that covers it.",
  unreadable: "Fix or replace the file that failed to read.",
  vocabulary: "Accept the proposed alias so both words find the document.",
  weak_answer: "Improve the document the answer came from.",
  pending: "The cause is worked out on the next scan.",
};

type StatusFilter = GapStatus | "working";

export function GapsPage() {
  const [status, setStatus] = useState<StatusFilter>("working");
  const [cause, setCause] = useState<string | null>(null);
  const [sort, setSort] = useState<"demand" | "recent" | "oldest">("demand");
  const [openId, setOpenId] = useState<string | null>(null);

  const list = useQuery({
    queryKey: ["gaps", status, cause, sort],
    queryFn: () =>
      api.gaps({
        status: status === "working" ? undefined : status,
        cause: cause ?? undefined,
        sort,
        limit: 100,
      }),
    refetchInterval: 30_000,
  });
  const data = list.data;

  if (list.isError) {
    return (
      <div className="page page--wide">
        <h1>Knowledge gaps</h1>
        <p className="error">{(list.error as Error).message}</p>
      </div>
    );
  }

  if (data && !data.enabled) {
    return (
      <div className="page page--wide">
        <div className="page__header">
          <h1>Knowledge gaps</h1>
        </div>
        <div className="empty-state">
          <h2>Knowledge gaps are off</h2>
          <p>{data.reason ?? "Turn on memory.gaps to collect the questions the knowledge base does not answer."}</p>
        </div>
      </div>
    );
  }

  const counts = data?.counts;
  const working = counts ? counts.open + counts.assigned + counts.fix_applied : 0;
  const gaps = data?.gaps ?? [];

  return (
    <div className="page page--wide gaps">
      <div className="page__header">
        <div>
          <h1>Knowledge gaps</h1>
          <p className="muted">
            Questions asked in the last {data?.window_days ?? 14} days that found nothing, got an answer that cited
            nothing, or that someone marked as not answered. A gap closes when asking it again finds a new document.
          </p>
        </div>
        <div className="segmented" role="tablist" aria-label="Sort">
          {(["demand", "recent", "oldest"] as const).map((value) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={sort === value}
              className="segmented__item"
              onClick={() => setSort(value)}
            >
              {value === "demand" ? "Most asked" : value === "recent" ? "Latest" : "Oldest"}
            </button>
          ))}
        </div>
      </div>

      <div className="chip-row" role="group" aria-label="Status">
        {(["working", "open", "assigned", "fix_applied", "closed", "rejected"] as const).map((value) => (
          <button
            key={value}
            type="button"
            className="chip"
            aria-pressed={status === value}
            onClick={() => setStatus(value)}
          >
            {STATUS_LABEL[value]}
            <span className="chip__count">{value === "working" ? working : counts?.[value] ?? 0}</span>
          </button>
        ))}
      </div>
      {data?.open_causes && Object.keys(data.open_causes).length > 0 ? (
        <div className="chip-row" role="group" aria-label="Cause">
          <button type="button" className="chip" aria-pressed={cause === null} onClick={() => setCause(null)}>
            Any cause
          </button>
          {Object.entries(data.open_causes).map(([value, count]) => (
            <button
              key={value}
              type="button"
              className="chip"
              aria-pressed={cause === value}
              onClick={() => setCause(cause === value ? null : value)}
            >
              {CAUSE_LABEL[value] ?? value}
              <span className="chip__count">{count}</span>
            </button>
          ))}
        </div>
      ) : null}

      {list.isLoading ? (
        <p className="muted">
          <span className="spinner" /> Loading…
        </p>
      ) : gaps.length === 0 ? (
        <div className="empty-state">
          <h2>{status === "working" ? "No open gaps" : `No ${STATUS_LABEL[status].toLowerCase()} gaps`}</h2>
          <p>
            Gaps appear when questions find nothing, or when someone presses Not answered under an answer.
          </p>
        </div>
      ) : (
        <ul className="gaps__list">
          {gaps.map((gap) => (
            <GapRow key={gap.id} gap={gap} open={openId === gap.id} onToggle={() => setOpenId(openId === gap.id ? null : gap.id)} />
          ))}
        </ul>
      )}
    </div>
  );
}

function GapRow({ gap, open, onToggle }: { gap: KnowledgeGap; open: boolean; onToggle: () => void }) {
  return (
    <li className={`card gaps__row${open ? " gaps__row--open" : ""}`}>
      <button type="button" className="gaps__summary" aria-expanded={open} onClick={onToggle}>
        <span className="gaps__question">{gap.question}</span>
        <span className="gaps__meta small muted">
          <span className={`badge gaps__status gaps__status--${gap.status}`}>{STATUS_LABEL[gap.status]}</span>{" "}
          {CAUSE_LABEL[gap.cause] ?? gap.cause} · asked {gap.demand.asks} time{gap.demand.asks === 1 ? "" : "s"}
          {gap.demand.sessions > 1 ? ` in ${gap.demand.sessions} sessions` : ""}
          {gap.owner ? ` · ${gap.owner}` : ""}
        </span>
      </button>
      {open ? <GapDetail id={gap.id} /> : null}
    </li>
  );
}

function GapDetail({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const { can } = usePermissions();
  const detail = useQuery({ queryKey: ["gap", id], queryFn: () => api.gap(id) });
  const [form, setForm] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [note, setNote] = useState<string | null>(null);

  const refresh = (gap: KnowledgeGapDetail) => {
    queryClient.setQueryData(["gap", id], gap);
    queryClient.invalidateQueries({ queryKey: ["gaps"] });
  };
  const act = useMutation({
    mutationFn: (body: Parameters<typeof api.gapAction>[1]) => api.gapAction(id, body),
    onSuccess: (result) => {
      refresh(result.gap);
      setForm(null);
      setValue("");
      setNote(null);
    },
  });
  const recheck = useMutation({
    mutationFn: () => api.recheckGap(id),
    onSuccess: (result) => {
      refresh(result.gap);
      setNote(
        result.closed
          ? `Closed: ${result.document?.path ?? "a new document"} answers it now.`
          : "Asked again: nothing new answers it yet, so it stays open.",
      );
    },
  });

  if (detail.isLoading) return <p className="muted gaps__detail">Loading…</p>;
  if (detail.isError || !detail.data) return <p className="error gaps__detail">{(detail.error as Error)?.message}</p>;
  const gap = detail.data;
  const manage = can("artifacts.manage") && gap.actions.length > 0;
  const working = gap.status === "open" || gap.status === "assigned" || gap.status === "fix_applied";
  const proposedAlias = typeof gap.cause_detail.candidate_id === "string" ? gap.cause_detail.candidate_id : null;

  const submit = () => {
    const text = value.trim();
    if (form === "assign") act.mutate({ action: "assign", owner: text || undefined });
    else if (form === "add_source") act.mutate({ action: "add_source", target: text });
    else if (form === "write_record") act.mutate({ action: "write_record", text });
    else if (form === "reject") act.mutate({ action: "reject", reason: text });
  };

  return (
    <div className="gaps__detail">
      <p className="small">
        <strong>{CAUSE_LABEL[gap.cause] ?? gap.cause}.</strong> {CAUSE_HINT[gap.cause] ?? ""}
      </p>
      {gap.resolution && gap.status === "closed" ? (
        <p className="small muted">Closed when asking again found {String(gap.resolution.path ?? "a new document")}.</p>
      ) : null}
      {gap.status === "rejected" && gap.resolution?.reason ? (
        <p className="small muted">Won't fix: {String(gap.resolution.reason)}</p>
      ) : null}

      <h3 className="small">Asked as</h3>
      <ul className="gaps__asks small">
        {gap.asks.map((ask, index) => (
          <li key={`${ask.asked_at}-${index}`}>
            “{ask.question}” <span className="muted">· {signalLabel(ask.signal)} · {ask.modality ?? "unknown"} · {when(ask.asked_at)}</span>
          </li>
        ))}
      </ul>

      {manage ? (
        <div className="gaps__actions">
          {working ? (
            <>
              <button type="button" className="btn btn--small btn--primary" disabled={recheck.isPending} onClick={() => recheck.mutate()}>
                {recheck.isPending ? "Asking…" : "Ask again"}
              </button>
              <button type="button" className="btn btn--small" onClick={() => setForm("assign")}>Assign</button>
              <button type="button" className="btn btn--small" onClick={() => setForm("add_source")}>Add a source</button>
              <button type="button" className="btn btn--small" onClick={() => setForm("write_record")}>Write a record</button>
              {proposedAlias ? (
                <button type="button" className="btn btn--small" onClick={() => act.mutate({ action: "accept_alias", candidate_id: proposedAlias })}>
                  Accept alias
                </button>
              ) : null}
              {gap.status !== "fix_applied" ? (
                <button type="button" className="btn btn--small" onClick={() => act.mutate({ action: "fix_applied" })}>
                  Mark fix applied
                </button>
              ) : null}
              <button type="button" className="btn btn--small btn--ghost" onClick={() => setForm("reject")}>Won't fix</button>
            </>
          ) : (
            <button type="button" className="btn btn--small" onClick={() => act.mutate({ action: "reopen" })}>Reopen</button>
          )}
        </div>
      ) : null}

      {form ? (
        <form
          className="gaps__form field"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          <label>
            {FORM_LABEL[form]}
            {form === "write_record" ? (
              <textarea rows={3} value={value} onChange={(event) => setValue(event.target.value)} autoFocus />
            ) : (
              <input value={value} onChange={(event) => setValue(event.target.value)} autoFocus />
            )}
          </label>
          <div className="gaps__actions">
            <button type="submit" className="btn btn--small btn--primary" disabled={act.isPending || (form !== "assign" && !value.trim())}>
              {act.isPending ? "Saving…" : "Save"}
            </button>
            <button type="button" className="btn btn--small btn--ghost" onClick={() => setForm(null)}>Cancel</button>
          </div>
        </form>
      ) : null}
      {act.isError ? <p className="error small">{(act.error as Error).message}</p> : null}
      {recheck.isError ? <p className="error small">{(recheck.error as Error).message}</p> : null}
      {note ? <p className="small">{note}</p> : null}

      {gap.history.length > 0 ? (
        <>
          <h3 className="small">History</h3>
          <ul className="gaps__history small muted">
            {gap.history.map((event, index) => (
              <li key={`${event.at}-${index}`}>
                {when(event.at)} · {event.action.replace(/_/g, " ")}
                {event.actor ? ` by ${event.actor}` : ""}
                {historyDetail(event.detail)}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}

const FORM_LABEL: Record<string, string> = {
  assign: "Who owns it (empty for yourself)",
  add_source: "A folder, a repository, a web page or gdrive:",
  write_record: "The answer, as a record the knowledge base keeps",
  reject: "Why it won't be fixed (it reopens if twice as many people ask)",
};

function signalLabel(signal: string): string {
  if (signal === "zero_results") return "found nothing";
  if (signal === "unsupported") return "answer cited nothing";
  if (signal === "not_answered") return "marked not answered";
  return signal;
}

function historyDetail(detail: Record<string, unknown>): string {
  const parts = Object.entries(detail)
    .filter(([, value]) => typeof value === "string" || typeof value === "number")
    .map(([key, value]) => `${key.replace(/_/g, " ")}: ${value}`);
  return parts.length ? ` (${parts.join(", ")})` : "";
}

function when(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}
