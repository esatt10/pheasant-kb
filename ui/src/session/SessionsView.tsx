import { useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Button, Checkbox, Field, Select, TextInput, serviceErrorMessage } from "../components/form";
import { saveDownload } from "../api/client";
import { usePermissions } from "../state/permissions";
import { Added, UndoStep } from "./StepDone";
import { sessionsApi } from "./records";
import { actionSays, approvalSays, costSays, kindSays, stateSays, type SessionRecord, type SessionStep } from "./recordsModel";
import "./session.css";

const when = (at: string) => new Date(at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

export function SessionsView() {
  const [params, setParams] = useSearchParams();
  const open = params.get("session");
  const show = (id: string | null) => setParams(id ? { view: "sessions", session: id } : { view: "sessions" });
  return (
    <div className="page sessions">
      <header className="page__header">
        <div>
          <h1>Sessions</h1>
          <p className="muted">What you asked the agent, what it did, and how it ended.</p>
        </div>
        {open ? <Button size="small" onClick={() => show(null)}>All sessions</Button> : <Link className="btn btn--small" to="/agent">Back to the agent</Link>}
      </header>
      {open ? <OneSession key={open} id={open} /> : <List onOpen={show} />}
    </div>
  );
}

function List({ onOpen }: { onOpen: (id: string) => void }) {
  const { can } = usePermissions();
  const [everyone, setEveryone] = useState(false);
  const list = useInfiniteQuery({
    queryKey: ["agent-sessions", everyone],
    queryFn: ({ pageParam }) => sessionsApi.list(everyone, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (page) => page.next ?? undefined,
  });
  const rows = list.data?.pages.flatMap((page) => page.sessions) ?? [];
  return (
    <>
      <div className="sessions__tools">
        {can("security.manage") ? <Checkbox label="Everyone's, without the words" checked={everyone} onChange={(event) => setEveryone(event.target.checked)} /> : null}
        <Button size="small" onClick={() => void saveDownload(sessionsApi.exportPath("csv", everyone), "agent-sessions.csv")}>Export CSV</Button>
        <Button size="small" onClick={() => void saveDownload(sessionsApi.exportPath("jsonl", everyone), "agent-sessions.jsonl")}>Export JSON lines</Button>
      </div>
      <Costs everyone={everyone} />
      {list.isError ? <p className="error" role="alert">{serviceErrorMessage(list.error)}</p> : null}
      {list.isSuccess && !rows.length ? <p className="muted">No sessions yet. Everything you ask the agent shows up here.</p> : null}
      <ul className="sessions__list">
        {rows.map((row) => (
          <li key={row.id}>
            <Button variant="plain" className="sessions__row" onClick={() => onOpen(row.id)}>
              <strong>{row.title ?? "Words not shown"}</strong>
              <span className="muted small">
                {everyone ? `${row.person} · ` : ""}{when(row.last_at)} · {row.steps} {row.steps === 1 ? "step" : "steps"} · {row.actions} {row.actions === 1 ? "change" : "changes"} · {costSays(row.cost)}
              </span>
            </Button>
          </li>
        ))}
      </ul>
      {list.hasNextPage ? <Button size="small" pending={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>Show more</Button> : null}
    </>
  );
}

function Costs({ everyone }: { everyone: boolean }) {
  const [open, setOpen] = useState(false);
  const [by, setBy] = useState("day");
  const costs = useQuery({
    queryKey: ["agent-costs", by, everyone],
    queryFn: () => sessionsApi.costs(by, everyone),
    enabled: open,
  });
  const told = costs.data;
  return (
    <details className="sessions__costs" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>What it cost</summary>
      <Field label="For each">
        <Select value={by} onChange={(event) => setBy(event.target.value)}>
          <option value="day">Day</option>
          <option value="week">Week</option>
          <option value="month">Month</option>
        </Select>
      </Field>
      {costs.isError ? <p className="error" role="alert">{serviceErrorMessage(costs.error)}</p> : null}
      {told ? (
        <>
          <p className="muted small">
            Last {told.days} days: {costSays(told.cost)}. {told.leaves_out}
          </p>
          <ul className="sessions__list">
            {told.rows.map((row) => (
              <li key={`${row.starts} ${row.person}`} className="sessions__cost">
                <span>{by === "day" ? row.starts : `${by === "week" ? "Week" : "Month"} from ${row.starts}`}{everyone ? ` · ${row.person}` : ""}</span>
                <span className="muted small">
                  {row.changes} {row.changes === 1 ? "change" : "changes"} · {costSays(row.cost)}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </details>
  );
}

function OneSession({ id }: { id: string }) {
  const client = useQueryClient();
  const held = useQuery({ queryKey: ["agent-session", id], queryFn: () => sessionsApi.read(id), retry: false });
  const forget = useMutation({
    mutationFn: () => sessionsApi.forget(id),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["agent-session", id] }),
  });
  if (held.isError) return <p className="error" role="alert">{serviceErrorMessage(held.error)}</p>;
  if (!held.data) return <p className="muted">Reading the session…</p>;
  const session = held.data;
  const { own } = session;
  return (
    <>
      <p className="muted">{session.title ? `${session.title} · ` : ""}{session.person} · {when(session.started_at)}</p>
      {session.opened_by.map((seen) => (
        <p key={seen.opened_at} className="banner banner--warn">{seen.viewer} read the words of this session on {when(seen.opened_at)}: “{seen.reason}”</p>
      ))}
      {session.words === "hidden" ? <Reason session={session} onOpened={(next) => client.setQueryData(["agent-session", id], next)} /> : null}
      {session.words === "deleted" ? <p className="muted">The words were deleted. What was done stays.</p> : null}
      <ol className="sessions__steps">{session.steps.map((step) => <Step key={step.id} step={step} own={own} />)}</ol>
      {own && session.words === "shown" ? (
        <p><Button size="small" pending={forget.isPending} onClick={() => forget.mutate()}>Delete the words</Button> <span className="muted small">What was done, when and by whom stays.</span></p>
      ) : null}
      {forget.isError ? <p className="error" role="alert">{serviceErrorMessage(forget.error)}</p> : null}
    </>
  );
}

function Reason({ session, onOpened }: { session: SessionRecord; onOpened: (next: SessionRecord) => void }) {
  const [reason, setReason] = useState("");
  const open = useMutation({ mutationFn: () => sessionsApi.open(session.id, reason), onSuccess: onOpened });
  return (
    <form
      className="sessions__reason"
      onSubmit={(event) => {
        event.preventDefault();
        open.mutate();
      }}
    >
      <Field label="Why do you need to read the words?" hint={`${session.person} can see who opened this session and why.`} error={open.isError ? serviceErrorMessage(open.error) : undefined}>
        <TextInput value={reason} maxLength={400} onChange={(event) => setReason(event.target.value)} />
      </Field>
      <Button type="submit" size="small" data-permission="security.manage" pending={open.isPending} disabled={reason.trim().length < 8}>Show the words</Button>
    </form>
  );
}

function Step({ step, own }: { step: SessionStep; own: boolean }) {
  const says = typeof step.result?.says === "string" ? step.result.says : null;
  const approved = approvalSays(step);
  const live = useQuery({ queryKey: ["agent-step", step.id], queryFn: () => sessionsApi.step(step.id), enabled: Boolean(own && step.can_undo), retry: false });
  return (
    <li className="sessions__step" data-kind={step.kind}>
      <p>
        <strong>{kindSays(step, own)}</strong>
        {step.kind === "ask" ? null : ` ${actionSays(step.action)}`}
        <span className="muted small"> · {stateSays(step.state)} · {when(step.at)}</span>
      </p>
      {step.said ? <blockquote>{step.said}</blockquote> : null}
      {says ? <p>{says}</p> : null}
      {step.error ? <p className="error small">{step.error}</p> : null}
      {step.run ? <p className="small">Run {step.run.id}: {step.run.state.replaceAll("_", " ")}{step.run.cost ? `, $${step.run.cost.toFixed(2)}` : ""} {step.run.link ? <Link to={step.run.link}>Open it</Link> : null}</p> : null}
      {live.data ? <Added step={live.data} /> : null}
      <p className="muted small">
        {[step.knowledge_base && `in ${step.knowledge_base}`, step.right && `needed ${step.right}`, step.level ? `level ${step.level}` : null, approved, costSays(step.cost)].filter(Boolean).join(" · ")}
      </p>
      {own && step.can_undo ? <UndoStep id={step.id} /> : null}
    </li>
  );
}
