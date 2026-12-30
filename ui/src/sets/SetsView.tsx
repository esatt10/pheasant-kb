import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { knowledgeBases } from "../api/knowledgeBases";
import { agent } from "../agent/workspaceStore";
import { Button, Field, Select, Switch, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { setsApi } from "./api";
import { SetCard } from "./SetCard";
import { SetEditor } from "./SetEditor";
import { asText, runWords, scheduleWords, type ActionSet } from "./model";
import "../learning/learning.css";
import "../session/session.css";
import "./sets.css";

const GROUPS = [
  ["mine", "Yours"],
  ["shared", "Shared with you"],
  ["ready", "Ready to use"],
] as const;

export function SetsView() {
  const navigate = useNavigate();
  const [editing, setEditing] = useState<ActionSet | "new" | null>(null);
  const [away, setAway] = useState(false);
  const held = useQuery({ queryKey: ["agent-sets", away], queryFn: () => setsApi.list(away), retry: false });
  const sets = held.data?.sets ?? [];
  const say = (text: string) => {
    navigate("/agent");
    agent.say(text);
  };
  const plan = (one: ActionSet) => {
    agent.draft(scheduleWords(one));
    navigate("/agent");
  };
  return (
    <div className="page sessions">
      <header className="page__header">
        <div>
          <h1>Sets</h1>
          <p className="muted">Steps you keep and run by name. A set does only what you may do yourself, and shows each step before it starts.</p>
        </div>
        <Link className="btn btn--small" to="/agent">Back to the agent</Link>
      </header>
      {editing && held.data ? (
        <SetEditor held={editing === "new" ? null : editing} listing={held.data} onDone={() => setEditing(null)} onClose={() => setEditing(null)} />
      ) : (
        <>
          <div className="sessions__tools">
            <Button variant="primary" disabled={!held.data} onClick={() => setEditing("new")}>Make a set</Button>
            <Switch label="Show the ones I put away" checked={away} onCheckedChange={setAway} />
          </div>
          {held.isLoading ? <SkeletonRows label="Loading your sets" /> : null}
          {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
          {away ? <Away sets={sets} loaded={held.isSuccess} /> : GROUPS.map(([origin, label]) => {
            const mine = sets.filter((one) => one.origin === origin);
            return mine.length ? (
              <section key={origin} aria-label={label}>
                <h2>{label} <span className="muted">{mine.length}</span></h2>
                <ul className="setcards">
                  {mine.map((one) => (
                    <SetCard key={one.id} held={one}>
                      <Button size="small" variant="primary" disabled={Boolean(one.problem)} onClick={() => say(runWords(one))}>Run</Button>
                      {one.can_edit ? <Button size="small" onClick={() => setEditing(one)}>Edit</Button> : <Copy held={one} />}
                      <Button size="small" disabled={Boolean(one.problem)} onClick={() => plan(one)}>Put on a schedule</Button>
                      {one.can_edit ? <More held={one} /> : null}
                    </SetCard>
                  ))}
                </ul>
              </section>
            ) : null;
          })}
          {held.isSuccess && !away && !sets.some((one) => one.origin === "mine") ? (
            <p className="muted">You have no sets of your own yet. Press Save as a set after any request, or say “Save that as Refresh an account”.</p>
          ) : null}
        </>
      )}
    </div>
  );
}

function useSetChange<T>(run: (value: T) => Promise<unknown>) {
  const client = useQueryClient();
  return useMutation({ mutationFn: run, onSuccess: () => void client.invalidateQueries({ queryKey: ["agent-sets"] }) });
}

function Away({ sets, loaded }: { sets: ActionSet[]; loaded: boolean }) {
  const back = useSetChange((id: string) => setsApi.bringBack(id));
  if (loaded && !sets.length) return <p className="muted">You have put nothing away.</p>;
  return (
    <>
      {back.isError ? <p className="error" role="alert">{serviceErrorMessage(back.error)}</p> : null}
      <ul className="setcards">
        {sets.map((one) => <SetCard key={one.id} held={one}><Button size="small" pending={back.isPending && back.variables === one.id} onClick={() => back.mutate(one.id)}>Bring back</Button></SetCard>)}
      </ul>
    </>
  );
}

function Copy({ held }: { held: ActionSet }) {
  const copy = useSetChange(() => setsApi.save({ name: `${held.name} (mine)`, about: held.about, tab: held.tab ?? "", steps: held.steps.map((step) => ({ do: step.do, ...step.values, ...(step.after.length ? { after: step.after } : {}), ...(step.goes_on ? { if_fails: "go on" } : {}) })) }));
  return (
    <>
      <Button size="small" pending={copy.isPending} disabled={Boolean(held.problem) || copy.isSuccess} onClick={() => copy.mutate(undefined)}>{copy.isSuccess ? "Copied" : "Make my own copy"}</Button>
      {copy.isError ? <p className="error small" role="alert">{serviceErrorMessage(copy.error)}</p> : null}
    </>
  );
}

function More({ held }: { held: ActionSet }) {
  const [open, setOpen] = useState(false);
  const bases = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, staleTime: 30_000, retry: false, enabled: open });
  const full = useQuery({ queryKey: ["agent-sets", "one", held.id, held.version], queryFn: () => setsApi.read(held.id), enabled: open });
  const share = useSetChange((kb: string | null) => setsApi.share(held.id, kb));
  const card = useSetChange((on: boolean) => setsApi.edit(held.id, { on_card: on }));
  const away = useSetChange(() => setsApi.putAway(held.id));
  const back = useSetChange((version: number) => {
    const old = full.data?.versions?.find((one) => one.version === version);
    return setsApi.edit(held.id, { version: held.version, name: old?.name, about: old?.about, steps: old?.steps });
  });
  const failed = [share, card, away, back].find((one) => one.isError);
  const older = (full.data?.versions ?? []).filter((one) => one.version !== held.version);
  return (
    <details className="setcard__more" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Share, versions and more</summary>
      <Field label="Share with" hint="Everyone who can open it may run the set with their own rights. Sharing never gives anyone a right.">
        <Select data-permission="artifacts.manage" value={held.shared_with ?? ""} disabled={share.isPending} onChange={(event) => share.mutate(event.target.value || null)}>
          <option value="">Only me</option>
          {(bases.data?.knowledge_bases ?? []).filter((one) => one.lifecycle === "active").map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
        </Select>
      </Field>
      <Switch label="Other agents may run it at your agent's address" checked={held.on_card} disabled={card.isPending} onCheckedChange={(on) => card.mutate(on)} />
      {older.length ? (
        <div>
          <p className="muted small">Earlier versions</p>
          <ul className="setcard__steps">
            {older.map((one) => (
              <li key={one.version}>
                Version {one.version}, {new Date(one.made_at).toLocaleDateString(undefined, { dateStyle: "medium" })}: {one.steps.map((step) => asText(step.do)).join(", ")}{" "}
                <Button size="small" pending={back.isPending && back.variables === one.version} onClick={() => back.mutate(one.version)}>Go back to it</Button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {failed ? <p className="error" role="alert">{serviceErrorMessage(failed.error)}</p> : null}
      <div><Button size="small" pending={away.isPending} onClick={() => away.mutate(undefined)}>Put it away</Button></div>
    </details>
  );
}

