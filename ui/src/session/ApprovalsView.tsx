import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ListCard } from "../agent/ListCard";
import { listsApi } from "../agent/listApi";
import { request } from "../api/client";
import { Button, serviceErrorMessage } from "../components/form";
import { StepDone } from "./StepDone";
import { approvalState, itemSays, leaves, openToPress, pressSays, type Approval, type Held, type OneApproval } from "./approvalsModel";
import "../learning/learning.css";
import "./session.css";

const path = (id: string) => `/approvals/${encodeURIComponent(id)}`;
const when = (at: string) => new Date(at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function Head({ title, says }: { title: string; says: string }) {
  return (
    <header className="page__header">
      <div>
        <h1>{title}</h1>
        <p className="muted">{says}</p>
      </div>
      <Link className="btn btn--small" to="/agent">Back to the agent</Link>
    </header>
  );
}

function ApprovedList({ id }: { id: string }) {
  const list = useQuery({ queryKey: ["agent-list", id], queryFn: () => listsApi.read(id), retry: false });
  if (list.isError) return <p className="error" role="alert">{serviceErrorMessage(list.error)}</p>;
  return list.data ? <ListCard shown={list.data} /> : <p className="muted">Reading it…</p>;
}

export function ApprovalView({ id }: { id: string }) {
  const client = useQueryClient();
  const held = useInfiniteQuery({
    queryKey: ["approval", id],
    queryFn: ({ pageParam }) => request<OneApproval>(`${path(id)}?after=${pageParam}`),
    initialPageParam: -1,
    getNextPageParam: (page) => page.next ?? undefined,
    retry: false,
  });
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      request<{ says: string; step?: string; can_undo?: boolean }>(path(id), { method: "POST", body: JSON.stringify({ approve }) }),
    onSuccess: () => void client.invalidateQueries(),
  });
  const one = held.data?.pages[0];
  const named = held.data?.pages.flatMap((page) => page.named) ?? [];
  return (
    <div className="page sessions">
      <Head title="Your approval" says="Your agent prepared this. Nothing happens until you press." />
      {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
      {held.isLoading ? <p className="muted">Reading it…</p> : null}
      {one?.list ? <ApprovedList id={one.list} /> : null}
      {one && !one.list ? (
        <section className={`fixcard${one.danger ? " fixcard--danger" : ""}`} aria-label={one.title}>
          <h2>{one.title}</h2>
          <p className="muted">{approvalState(one.state)}{one.state === "waiting" ? `, until ${when(one.expires_at)}` : ""}</p>
          {one.rows?.length ? (
            <dl className="fixcard__rows">{one.rows.map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}</dl>
          ) : null}
          {(one.warnings ?? []).map((warning) => <p key={warning} className="fixcard__warning">{warning}</p>)}
          {one.then_says?.length ? <ol start={2}>{one.then_says.map((said) => <li key={said}>{said}</li>)}</ol> : null}
          {named.length ? (
            <>
              <h3>{one.total.toLocaleString("en-US")} {one.total === 1 ? "item" : "items"}</h3>
              <ol className="fixcard__items approval__items">
                {named.map((item) => <li key={item.n}><span>{item.label}</span>{itemSays(item) ? <span className="muted small">{itemSays(item)}</span> : null}</li>)}
              </ol>
              {held.hasNextPage ? <Button size="small" pending={held.isFetchingNextPage} onClick={() => void held.fetchNextPage()}>Show more</Button> : null}
            </>
          ) : one.items?.length ? (
            <ol className="fixcard__items">{one.items.map((item) => <li key={item.address}><span>{item.address}</span>{item.why ? <span className="muted">{item.why}</span> : null}</li>)}</ol>
          ) : null}
          {decide.isError ? <p className="error" role="alert">{serviceErrorMessage(decide.error)}</p> : null}
          {openToPress(one) ? (
            one.can_press ? (
              <div className="fixcard__actions">
                <Button variant={one.danger ? "danger" : "primary"} pending={decide.isPending} onClick={() => decide.mutate(true)}>{pressSays(one)}</Button>
                <Button disabled={decide.isPending} onClick={() => decide.mutate(false)}>Decline</Button>
              </div>
            ) : <p className="muted">Sign in as yourself to press it. A shared key cannot.</p>
          ) : null}
        </section>
      ) : null}
      {one?.result?.says ? <StepDone key={one.result.step} title={one.title} says={one.result.says} step={one.result.step} /> : null}
    </div>
  );
}

export function ApprovalsView() {
  const client = useQueryClient();
  const waiting = useQuery({ queryKey: ["approvals"], queryFn: () => request<{ approvals: Approval[] }>("/approvals"), retry: false });
  const held = useQuery({ queryKey: ["held"], queryFn: () => request<{ held: Held[]; days: number }>("/held"), retry: false });
  const back = useMutation({
    mutationFn: (id: string) => request(`/held/${encodeURIComponent(id)}/restore`, { method: "POST" }),
    onSuccess: () => void client.invalidateQueries(),
  });
  const cards = waiting.data?.approvals ?? [];
  const items = held.data?.held ?? [];
  const now = Date.now();
  return (
    <div className="page sessions">
      <Head title="Approvals" says="What waits for your press, and what you deleted that can still come back." />
      <h2>Waiting for you</h2>
      {waiting.isError ? <p className="error" role="alert">{serviceErrorMessage(waiting.error)}</p> : null}
      {waiting.isSuccess && !cards.length ? <p className="muted">Nothing waits for you.</p> : null}
      <ul className="sessions__list">
        {cards.map((one) => (
          <li key={one.id}>
            <Link className="sessions__row" to={`/agent?approval=${encodeURIComponent(one.id)}`}>
              <strong>{one.title}</strong>
              <span className="muted small">Until {when(one.expires_at)}</span>
            </Link>
          </li>
        ))}
      </ul>
      <h2>Deleted, kept for now</h2>
      {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
      {held.isSuccess && !items.length ? <p className="muted">Nothing is held. What you delete stays here for {held.data.days} days.</p> : null}
      {back.isError ? <p className="error" role="alert">{serviceErrorMessage(back.error)}</p> : null}
      <ul className="sessions__list">
        {items.map((one) => (
          <li key={one.id} className="held__row">
            <span><strong>{one.label}</strong> <span className="muted small">{one.kind.replace("_", " ")}{one.kb_id ? ` in ${one.kb_id}` : ""} · {leaves(one.until, now)}</span></span>
            <Button size="small" data-permission="artifacts.manage" pending={back.isPending && back.variables === one.id} disabled={back.isPending} onClick={() => back.mutate(one.id)}>Bring back</Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function WaitingLink() {
  const waiting = useQuery({ queryKey: ["approvals"], queryFn: () => request<{ approvals: Approval[] }>("/approvals"), retry: false, staleTime: 30_000 });
  const count = waiting.data?.approvals.length ?? 0;
  return <Link to="/agent?view=approvals">Approvals{count ? ` (${count})` : ""}</Link>;
}
