import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { OpenItem, PickItem, itemMark } from "../agent/OpenItem";
import { Button, Select } from "../components/form";
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { Watch, WatchChange, WatchNotice } from "../api/types";
import { verificationLabel } from "../util/verification";
import { useSession } from "../state/session";
import { preparedApi } from "../watches/api";
import { PauseBar } from "../watches/PauseBar";
import { ReadyForYou } from "../watches/ReadyForYou";
import "../watches/ready.css";

const VIEWS = ["ready", "questions", "notices"] as const;
type View = (typeof VIEWS)[number];

export function WatchesPage() {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<string | null>(params.get("watch"));
  const watches = useQuery({ queryKey: ["watches"], queryFn: () => api.watches(), refetchInterval: 60_000 });
  const notices = useQuery({ queryKey: ["watches", "notices"], queryFn: () => api.watchNotices() });
  const prepared = useQuery({ queryKey: ["prepared"], queryFn: preparedApi.view, refetchInterval: 15_000 });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["watches"] });
  const update = useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: { state?: "active" | "paused"; seen?: boolean } }) =>
      api.updateWatch(id, changes),
    onSuccess: refresh,
  });
  const unwatch = useMutation({ mutationFn: (id: string) => api.unwatch(id), onSuccess: refresh });
  const readAll = useMutation({ mutationFn: () => api.readWatchNotices(), onSuccess: refresh });

  const list = watches.data?.watches ?? [];
  const unreadNotices = (notices.data?.notices ?? []).filter((notice) => !notice.read);
  const agent = prepared.data;
  const waiting = agent?.ready.length ?? 0;
  const asked = params.get("view");
  const view: View =
    VIEWS.find((name) => name === asked) ??
    (params.get("item") || (!params.get("watch") && (agent?.available || waiting)) ? "ready" : "questions");
  const counted = (label: string, count: number) => (count ? `${label} (${count})` : label);
  const labels: Record<View, string> = {
    ready: counted("Ready for you", waiting),
    questions: "Questions",
    notices: counted("Notices", unreadNotices.length),
  };
  return (
    <div className="page watches">
      <OpenItem kind="watch" id={view === "questions" ? open : null} />
      <h1>Watches</h1>
      {agent ? <PauseBar view={agent} /> : null}
      <div className="segmented watches__tabs" role="tablist" aria-label="View">
        {VIEWS.map((name) => (
          <Button key={name} variant="plain" role="tab" aria-selected={view === name} className="segmented__item" onClick={() => setParams({ view: name })}>
            {labels[name]}
          </Button>
        ))}
      </div>
      {view === "ready" ? (
        agent ? <ReadyForYou view={agent} chosen={params.get("item")} /> : prepared.isError ? (
          <p className="error" role="alert">{(prepared.error as Error).message}</p>
        ) : <p className="muted">Loading…</p>
      ) : null}
      {view === "notices" ? (
        <section className="watches__notices" aria-label="Notices">
          <div className="watches__notices-head">
            <h2>Notices</h2>
            <Button size="small" onClick={() => readAll.mutate()} disabled={readAll.isPending || !unreadNotices.length}>
              Mark all read
            </Button>
          </div>
          {unreadNotices.length ? null : <p className="muted">You have no unread notices.</p>}
          <ul>
            {unreadNotices.map((notice) => (
              <NoticeRow key={notice.id} notice={notice} />
            ))}
          </ul>
        </section>
      ) : null}
      {view === "questions" ? (
        <>
          <p className="muted">
            Questions you watch are asked again after a sync when the documents behind their answer change. Type
            <code> @watch </code> before a question in the chat, or use Watch on an answer.
          </p>
          {watches.data && !watches.data.enabled ? (
            <p className="msg__hint">Watching is turned off for this knowledge base.</p>
          ) : null}
          {watches.isLoading ? <p className="muted">Loading…</p> : null}
          {watches.isError ? <p className="error">{(watches.error as Error).message}</p> : null}
          {watches.data && list.length === 0 ? <p className="muted">You are not watching anything yet.</p> : null}
          <ul className="watches__list">
            {list.map((watch) => (
              <li key={watch.id} {...itemMark("watch", watch.id)} className={`watches__item${watch.unread ? " watches__item--unread" : ""}`}>
                <WatchRow
                  watch={watch}
                  open={open === watch.id}
                  onToggle={() => setOpen(open === watch.id ? null : watch.id)}
                  onSeen={() => update.mutate({ id: watch.id, changes: { seen: true } })}
                  onPause={() =>
                    update.mutate({ id: watch.id, changes: { state: watch.state === "active" ? "paused" : "active" } })
                  }
                  onUnwatch={() => unwatch.mutate(watch.id)}
                  busy={update.isPending || unwatch.isPending}
                />
              </li>
            ))}
          </ul>
          {update.isError ? <p className="error small">{(update.error as Error).message}</p> : null}
          {unwatch.isError ? <p className="error small">{(unwatch.error as Error).message}</p> : null}
        </>
      ) : null}
    </div>
  );
}

function NoticeRow({ notice }: { notice: WatchNotice }) {
  const who = notice.actor ? ` by ${notice.actor}` : "";
  return (
    <li className="watches__notice">
      <strong>{notice.question || notice.title}</strong>
      <span>
        {" "}
        was {notice.label.toLowerCase()}
        {who}. {notice.restorable ? "Your watch is paused and resumes if it is restored." : "Your watch has ended."}
      </span>
      {notice.last_answer ? <p className="muted small">Last answer: {notice.last_answer}</p> : null}
    </li>
  );
}

function WatchRow({
  watch,
  open,
  onToggle,
  onSeen,
  onPause,
  onUnwatch,
  busy,
}: {
  watch: Watch;
  open: boolean;
  onToggle: () => void;
  onSeen: () => void;
  onPause: () => void;
  onUnwatch: () => void;
  busy: boolean;
}) {
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const status =
    watch.state === "paused"
      ? watch.pause_reason === "archived"
        ? "paused while archived"
        : "paused"
      : watch.unread
        ? `${watch.unread} new answer${watch.unread === 1 ? "" : "s"}`
        : watch.rechecked
          ? "up to date"
          : "watched for removal";
  return (
    <>
      <div className="watches__row">
        <PickItem kind="watch" id={watch.id} name={watch.question || watch.title} />
        <Button variant="plain" className="watches__title" onClick={onToggle} aria-expanded={open}>
          {watch.question || watch.title}
        </Button>
        <span className={`pill${watch.unread ? " pill--warn" : ""}`}>{status}</span>
      </div>
      <p className="muted small">
        Version {watch.version}
        {watch.changed_at ? ` · changed ${new Date(watch.changed_at).toLocaleString()}` : ""}
        {watch.checked_at ? ` · checked ${new Date(watch.checked_at).toLocaleString()}` : ""}
        {watch.watchers > 1 ? ` · ${watch.watchers} people watch it` : ""}
      </p>
      <div className="watches__actions">
        {watch.unread ? (
          <Button size="small" onClick={onSeen} disabled={busy}>
            Mark seen
          </Button>
        ) : null}
        <Button size="small" onClick={onPause} disabled={busy || watch.archived}>
          {watch.state === "active" ? "Pause" : "Resume"}
        </Button>
        <Button size="small"
          onClick={() => {
            dispatch({ type: "open-artifact", id: watch.artifact_id });
            navigate(`/artifacts?artifact=${encodeURIComponent(watch.artifact_id)}`);
          }}
        >
          Open
        </Button>
        <Button variant="ghost" size="small" onClick={onUnwatch} disabled={busy}>
          Unwatch
        </Button>
      </div>
      {watch.rechecked ? <VerifyControl watch={watch} /> : null}
      {open && watch.rechecked ? <Changes id={watch.id} /> : null}
    </>
  );
}

function VerifyControl({ watch }: { watch: Watch }) {
  const queryClient = useQueryClient();
  const [days, setDays] = useState<string>("90");
  const settle = { onSuccess: () => queryClient.invalidateQueries({ queryKey: ["watches"] }) };
  const verify = useMutation({
    mutationFn: () => api.verifyWatch(watch.id, days === "none" ? null : Number(days)),
    ...settle,
  });
  const clear = useMutation({ mutationFn: () => api.unverifyWatch(watch.id), ...settle });
  const mark = watch.verification;
  return (
    <div className="watches__actions">
      {mark ? (
        <span className={`pill${mark.state === "verified" ? " pill--verified" : " pill--warn"}`}>
          {verificationLabel(mark)}
        </span>
      ) : null}
      <Select compact
        aria-label="Verify for"
        value={days}
        onChange={(event) => setDays(event.target.value)}
      >
        <option value="30">30 days</option>
        <option value="90">90 days</option>
        <option value="180">180 days</option>
        <option value="none">Until it changes</option>
      </Select>
      <Button size="small" onClick={() => verify.mutate()} disabled={verify.isPending}>
        {mark ? "Verify again" : "Verify"}
      </Button>
      {mark ? (
        <Button variant="ghost" size="small" onClick={() => clear.mutate()} disabled={clear.isPending}>
          Remove verification
        </Button>
      ) : null}
      {verify.isError ? <span className="error small">{(verify.error as Error).message}</span> : null}
      {clear.isError ? <span className="error small">{(clear.error as Error).message}</span> : null}
    </div>
  );
}

function Changes({ id }: { id: string }) {
  const changes = useQuery({ queryKey: ["watches", id, "changes"], queryFn: () => api.watchChanges(id) });
  if (changes.isLoading) return <p className="muted small">Loading changes…</p>;
  if (changes.isError) return <p className="error small">{(changes.error as Error).message}</p>;
  const rows = changes.data?.changes ?? [];
  if (rows.length === 0) return <p className="muted small">The answer has not changed since you started watching.</p>;
  return (
    <ol className="watches__changes">
      {rows.map((change) => (
        <ChangeRow key={change.id} change={change} />
      ))}
    </ol>
  );
}

function ChangeRow({ change }: { change: WatchChange }) {
  const moved = [
    ...(change.documents?.added ?? []).map((d) => `added ${d.path ?? d.document}`),
    ...(change.documents?.modified ?? []).map((d) => `changed ${d.path ?? d.document}`),
    ...(change.documents?.removed ?? []).map((d) => `removed ${d.path ?? d.document}`),
  ];
  return (
    <li className={`watches__change${change.unread ? " watches__change--unread" : ""}`}>
      <p className="small">
        <strong>Version {change.version}</strong> · {new Date(change.created_at).toLocaleString()}
        {moved.length ? ` · ${moved.join(", ")}` : ""}
      </p>
      <div className="watches__diff">
        <div>
          <div className="muted small">Before</div>
          <p className="watches__before">{change.before || "(no answer)"}</p>
        </div>
        <div>
          <div className="muted small">Now</div>
          <p className="watches__after">{change.after || "(no answer)"}</p>
        </div>
      </div>
    </li>
  );
}
