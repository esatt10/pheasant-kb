import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useAim } from "../agent/aim";
import { PickItem, itemMark, useOpenItem } from "../agent/OpenItem";
import { Button, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { Listen } from "../speech/Listen";
import { AnswerText } from "./AnswerText";
import { CheckCard } from "./CheckCard";
import { schedulesApi, type Task, type TaskAction, type TaskRun } from "./api";
import { DID, day, runSays, whyHere } from "./model";
import "./schedules.css";

export function TaskRow({ task, workspace }: { task: Task; workspace?: boolean }) {
  const client = useQueryClient();
  const { at, open: openBase } = useAim();
  const [open, setOpen] = useState(false);
  useOpenItem("task", open ? task.id : null, task.task);
  const [editing, setEditing] = useState(false);
  const [sure, setSure] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: ["schedules"] });
  const act = useMutation({ mutationFn: (action: TaskAction) => at(() => schedulesApi.act(task, action)), onSettled: refresh });
  const run = useMutation({ mutationFn: () => at(() => schedulesApi.run(task.id)), onSettled: refresh });
  const remove = useMutation({ mutationFn: () => at(() => schedulesApi.remove(task.id)), onSettled: refresh });
  const failed = act.error ?? run.error ?? remove.error;
  const why = whyHere(task);
  if (editing) return <li><CheckCard editing={task} workspace={workspace} onSaved={() => setEditing(false)} onClose={() => setEditing(false)} /></li>;
  return (
    <li className="tasks__item" data-task={task.id} {...itemMark("task", task.id)}>
      <p className="tasks__name"><PickItem kind="task" id={task.id} name={task.task} />{task.task}</p>
      <p className="muted small">
        {task.when}{task.next ? `. Next: ${day(task.next, task.rule.tz)}` : ""}{task.place ? `. Prepares a post for ${task.place}` : ""}
      </p>
      {why ? <p className="small tasks__why">{why}</p> : null}
      {task.last_run ? <p className="muted small">Last run {day(task.last_run.due_at, task.rule.tz)}: {runSays(task.last_run)}{task.unopened ? `. ${task.unopened} not opened` : ""}</p> : null}
      <div className="taskcard__actions">
        {task.post_waiting ? <Link className="btn btn--small btn--primary" onClick={() => openBase()} to={`/watches?item=${encodeURIComponent(task.post_waiting)}`}>Look at the post</Link> : null}
        {task.state === "proposed" ? <Button size="small" variant="primary" onClick={() => act.mutate("approve")} pending={act.isPending}>Save it</Button> : null}
        {task.ask_to_keep ? <Button size="small" variant="primary" onClick={() => act.mutate("keep")} pending={act.isPending}>Keep it</Button> : null}
        {task.last_run ? <Button size="small" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide results" : "Results"}</Button> : null}
        {task.state === "active" ? <Button size="small" onClick={() => run.mutate()} pending={run.isPending}>Run now</Button> : null}
        <Button size="small" onClick={() => setEditing(true)}>{task.ask_to_keep ? "Make it rarer" : "Edit"}</Button>
        {task.state === "active" ? <Button size="small" onClick={() => act.mutate("pause")} pending={act.isPending}>Pause</Button> : null}
        {task.state === "finished" && task.why_paused ? <Button size="small" variant="primary" onClick={() => act.mutate("renew")} pending={act.isPending}>Renew</Button> : null}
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
  const { at } = useAim();
  const found = useQuery({
    queryKey: ["schedules", task.id, "results", task.last_run?.id, task.last_run?.state],
    queryFn: () => at(() => schedulesApi.results(task.id)),
  });
  if (found.isLoading) return <SkeletonRows label="Loading results" />;
  if (found.isError) return <p className="error small" role="alert">{serviceErrorMessage(found.error)}</p>;
  return <ol className="tasks__runs">{(found.data?.results ?? []).map((run) => <RunRow key={run.id} run={run} zone={task.rule.tz} schedule={task.id} />)}</ol>;
}

export function RunRow({ run, zone, schedule }: { run: TaskRun; zone: string; schedule: string }) {
  const here = useRef<HTMLLIElement>(null);
  const count = Object.values(run.changed).reduce<number>((sum, pages) => sum + (Array.isArray(pages) ? pages.length : 0), 0);
  return (
    <li ref={here}>
      <p className="small"><strong>{day(run.due_at, zone)}</strong>: {runSays(run)}{count ? `, ${count} changed ${count === 1 ? "page" : "pages"}` : ""}</p>
      {run.error ? <p className="small tasks__why">{run.error}</p> : null}
      {run.did?.length ? (
        <ul className="tasks__did">
          {run.did.map((one, at) => (
            <li key={at}>
              <span className="tasks__state">{DID[one.state]}</span> {one.says}{" "}
              {one.approval ? <Link to={`/agent?approval=${encodeURIComponent(one.approval)}`}>Decide</Link> : null}
              {one.step && run.session ? <Link to={`/agent?view=sessions&session=${encodeURIComponent(run.session)}`}>See or undo it</Link> : null}
            </li>
          ))}
        </ul>
      ) : run.answer ? (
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
