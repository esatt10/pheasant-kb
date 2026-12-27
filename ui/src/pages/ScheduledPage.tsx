import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, Field, TextArea, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { AnswerText } from "../schedules/AnswerText";
import { Listen } from "../speech/Listen";
import { CheckCard } from "../schedules/CheckCard";
import { schedulesApi, type Task, type TaskAction, type TaskRun } from "../schedules/api";
import { GROUPS, day, groupOf, runSays, whyHere } from "../schedules/model";

export function ScheduledPage() {
  const client = useQueryClient();
  const [words, setWords] = useState("");
  const [asking, setAsking] = useState<string | null>(null);
  const listing = useQuery({ queryKey: ["schedules"], queryFn: schedulesApi.list, refetchInterval: 15_000 });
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
      <p className="muted">Tasks pheasant does for you later or again. Each one reads what you can open and writes you a result.</p>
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
            {listing.data.ready_made.length ? (
              <div className="tasks__made" aria-label="Ready-made tasks">
                {listing.data.ready_made.map((made) => (
                  <Button key={made.ask} size="small" title={made.about} onClick={() => setAsking(made.ask)}>{made.title}</Button>
                ))}
              </div>
            ) : null}
          </form>
        ) : <CheckCard text={asking} onSaved={done} onClose={() => setAsking(null)} />
      ) : null}
      {listing.data?.available && !tasks.length ? <p className="muted">You have no scheduled tasks yet.</p> : null}
      {GROUPS.map((group) => {
        const mine = tasks.filter((task) => groupOf(task) === group.id);
        return mine.length ? (
          <section key={group.id} aria-label={group.label}>
            <h2>{group.label} <span className="muted">{mine.length}</span></h2>
            <ul className="tasks__list">{mine.map((task) => <TaskRow key={task.id} task={task} />)}</ul>
          </section>
        ) : null;
      })}
    </div>
  );
}

function TaskRow({ task }: { task: Task }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [sure, setSure] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: ["schedules"] });
  const act = useMutation({ mutationFn: (action: TaskAction) => schedulesApi.act(task, action), onSettled: refresh });
  const run = useMutation({ mutationFn: () => schedulesApi.run(task.id), onSettled: refresh });
  const remove = useMutation({ mutationFn: () => schedulesApi.remove(task.id), onSettled: refresh });
  const failed = act.error ?? run.error ?? remove.error;
  const why = whyHere(task);
  if (editing) return <li><CheckCard editing={task} onSaved={() => setEditing(false)} onClose={() => setEditing(false)} /></li>;
  return (
    <li className="tasks__item" data-task={task.id}>
      <p className="tasks__name">{task.task}</p>
      <p className="muted small">
        {task.when}{task.next ? `. Next: ${day(task.next, task.rule.tz)}` : ""}{task.place ? `. Prepares a post for ${task.place}` : ""}
      </p>
      {why ? <p className="small tasks__why">{why}</p> : null}
      {task.last_run ? <p className="muted small">Last run {day(task.last_run.due_at, task.rule.tz)}: {runSays(task.last_run)}{task.unopened ? `. ${task.unopened} not opened` : ""}</p> : null}
      <div className="taskcard__actions">
        {task.post_waiting ? <Link className="btn btn--small btn--primary" to={`/watches?item=${encodeURIComponent(task.post_waiting)}`}>Look at the post</Link> : null}
        {task.state === "proposed" ? <Button size="small" variant="primary" onClick={() => act.mutate("approve")} pending={act.isPending}>Save it</Button> : null}
        {task.ask_to_keep ? <Button size="small" variant="primary" onClick={() => act.mutate("keep")} pending={act.isPending}>Keep it</Button> : null}
        {task.last_run ? <Button size="small" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide results" : "Results"}</Button> : null}
        {task.state === "active" ? <Button size="small" onClick={() => run.mutate()} pending={run.isPending}>Run now</Button> : null}
        <Button size="small" onClick={() => setEditing(true)}>{task.ask_to_keep ? "Make it rarer" : "Edit"}</Button>
        {task.state === "active" ? <Button size="small" onClick={() => act.mutate("pause")} pending={act.isPending}>Pause</Button> : null}
        {task.state === "paused" ? <Button size="small" onClick={() => act.mutate("resume")} pending={act.isPending}>Resume</Button> : null}
        {sure ? (
          <>
            <Button size="small" variant="danger" onClick={() => remove.mutate()} pending={remove.isPending}>Delete it and its results</Button>
            <Button size="small" variant="ghost" onClick={() => setSure(false)}>Keep</Button>
          </>
        ) : <Button size="small" variant="ghost" onClick={() => setSure(true)}>Delete</Button>}
      </div>
      {failed ? <p className="error small" role="alert">{serviceErrorMessage(failed)}</p> : null}
      {open ? <Results task={task} /> : null}
    </li>
  );
}

function Results({ task }: { task: Task }) {
  const found = useQuery({
    queryKey: ["schedules", task.id, "results", task.last_run?.id, task.last_run?.state],
    queryFn: () => schedulesApi.results(task.id),
  });
  if (found.isLoading) return <SkeletonRows label="Loading results" />;
  if (found.isError) return <p className="error small" role="alert">{serviceErrorMessage(found.error)}</p>;
  return <ol className="tasks__runs">{(found.data?.results ?? []).map((run) => <RunRow key={run.id} run={run} zone={task.rule.tz} schedule={task.id} />)}</ol>;
}

function RunRow({ run, zone, schedule }: { run: TaskRun; zone: string; schedule: string }) {
  const here = useRef<HTMLLIElement>(null);
  const count = Object.values(run.changed).reduce<number>((sum, pages) => sum + (Array.isArray(pages) ? pages.length : 0), 0);
  return (
    <li ref={here}>
      <p className="small"><strong>{day(run.due_at, zone)}</strong>: {runSays(run)}{count ? `, ${count} changed ${count === 1 ? "page" : "pages"}` : ""}</p>
      {run.error ? <p className="small tasks__why">{run.error}</p> : null}
      {run.answer ? (
        <>
          <AnswerText answer={run.answer} citations={run.citations} />
          <div className="msg__actions">
            <Listen
              item={{ kind: "scheduled", id: `${schedule}/${run.id}` }}
              target={here}
              pages={Object.fromEntries(run.citations.map((c) => [c.index ?? 0, c.relative_path ?? c.title ?? ""]))}
            />
          </div>
        </>
      ) : null}
    </li>
  );
}
