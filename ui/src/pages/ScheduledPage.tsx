import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { AgentSettings } from "../agent/AgentSettings";
import "../agent/agent.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Field, SegmentedControl, TextArea, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { CheckCard } from "../schedules/CheckCard";
import { TaskRow } from "../schedules/TaskRow";
import { WorkspaceAgentPanel } from "../schedules/WorkspaceAgentPanel";
import { usePermissions } from "../state/permissions";
import { schedulesApi } from "../schedules/api";
import { GROUPS, groupOf } from "../schedules/model";

export function ScheduledPage() {
  const [params, setParams] = useSearchParams();
  const { can } = usePermissions();
  const asked = params.get("view");
  const view = asked === "agent" || (asked === "workspace" && can("security.manage")) ? asked : "tasks";
  const tabs = (
    <SegmentedControl
      aria-label="Scheduled"
      value={view}
      onChange={(next: "tasks" | "workspace" | "agent") => setParams(next === "tasks" ? {} : { view: next })}
      options={[{ value: "tasks", label: "Yours" }, ...(can("security.manage") ? [{ value: "workspace" as const, label: "Workspace" }] : []), { value: "agent", label: "Work prepared for you" }]}
    />
  );
  if (view === "agent") return <div className="page tasks"><h1>Scheduled</h1>{tabs}<AgentSettings /></div>;
  return <Tasks key={view} tabs={tabs} workspace={view === "workspace"} />;
}

function Tasks({ tabs, workspace }: { tabs: ReactNode; workspace: boolean }) {
  const client = useQueryClient();
  const [words, setWords] = useState("");
  const [asking, setAsking] = useState<string | null>(null);
  const listing = useQuery({ queryKey: ["schedules", workspace ? "workspace" : "mine"], queryFn: () => schedulesApi.list(workspace), refetchInterval: 15_000 });
  const tasks = listing.data?.schedules ?? [];
  const done = () => {
    setAsking(null);
    setWords("");
    void client.invalidateQueries({ queryKey: ["schedules"] });
  };
  if (listing.isLoading) return <div className="page"><h1>Scheduled</h1><SkeletonRows label="Loading your tasks" /></div>;
  return (
    <div className="page tasks">
      <h1>Scheduled</h1>
      {tabs}
      {workspace ? <WorkspaceAgentPanel /> : null}
      <p className="muted">{workspace ? "Tasks the Workspace agent does for everyone, with only the rights you tick." : "Tasks pheasant does for you later or again."} Each one reads and writes a result, or does the steps you approved.</p>
      {listing.data?.available && listing.data.most ? <p className="muted small">{workspace ? "The workspace uses" : "You use"} {listing.data.used ?? 0} of {listing.data.most}, across every knowledge base.</p> : null}
      {listing.isError ? <p className="error" role="alert">{serviceErrorMessage(listing.error)}</p> : null}
      {listing.data && !listing.data.available ? <p className="msg__hint">Scheduled tasks are turned off in this install.</p> : null}
      {listing.data?.available && listing.data.mode !== "running" ? (
        <p className="msg__hint">
          {listing.data.mode === "counting"
            ? "This install only counts what tasks would do. Nothing runs until an Admin switches it on."
            : "Work that runs by itself is not switched on yet. An Admin can start it."}
        </p>
      ) : null}
      {listing.data?.paused_for_everyone ? <p className="msg__hint">An Admin paused all work that runs by itself.</p> : null}
      {listing.data?.available ? (
        asking === null ? (
          <form
            className="tasks__ask"
            onSubmit={(event) => {
              event.preventDefault();
              if (words.trim()) setAsking(words);
            }}
          >
            <Field label="What should I do, and when?">
              <TextArea rows={2} value={words} placeholder="Every Monday at 8, tell me what changed in the refund docs" onChange={(event) => setWords(event.target.value)} />
            </Field>
            <Button type="submit" variant="primary" disabled={!words.trim()}>Check it</Button>
            {listing.data.ready_made.length && !workspace ? (
              <div className="tasks__made" aria-label="Ready-made tasks">
                {listing.data.ready_made.map((made) => (
                  <Button key={made.ask} size="small" title={made.about} onClick={() => setAsking(made.ask)}>{made.title}</Button>
                ))}
              </div>
            ) : null}
          </form>
        ) : <CheckCard text={asking} workspace={workspace} onSaved={done} onClose={() => setAsking(null)} />
      ) : null}
      {listing.data?.available && !tasks.length ? <p className="muted">{workspace ? "There are no workspace schedules yet." : "You have no scheduled tasks yet."}</p> : null}
      {GROUPS.map((group) => {
        const mine = tasks.filter((task) => groupOf(task) === group.id);
        return mine.length ? (
          <section key={group.id} aria-label={group.label}>
            <h2>{group.label} <span className="muted">{mine.length}</span></h2>
            <ul className="tasks__list">{mine.map((task) => <TaskRow key={task.id} task={task} workspace={workspace} />)}</ul>
          </section>
        ) : null;
      })}
    </div>
  );
}
