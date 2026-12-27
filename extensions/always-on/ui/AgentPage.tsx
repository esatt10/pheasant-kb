import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, Field, TextInput, serviceErrorMessage } from "@pheasant/ui/components/form";
import { usePermissions } from "@pheasant/ui/state/permissions";
import { preparedApi } from "@pheasant/ui/watches/api";
import { PauseBar } from "@pheasant/ui/watches/PauseBar";
import { spentSays, usedSays } from "@pheasant/ui/watches/model";
import "@pheasant/ui/watches/ready.css";
import { agentApi, type AgentRules, type Mode } from "./api";
import { LIMITS, MODES, MAY, outcomeSays, share } from "./model";

export function AgentPage() {
  const client = useQueryClient();
  const manage = usePermissions().can("settings.manage");
  const rules = useQuery({ queryKey: ["agent-rules"], queryFn: agentApi.rules });
  const mine = useQuery({ queryKey: ["prepared"], queryFn: preparedApi.view });
  const refresh = () => Promise.all([client.invalidateQueries({ queryKey: ["agent-rules"] }), client.invalidateQueries({ queryKey: ["prepared"] })]);
  return (
    <div className="page agent">
      <h1>Always-on agent</h1>
      <p className="muted">It looks at what changed and prepares work for one person at a time. It never sends or changes anything by itself.</p>
      {mine.data ? <PauseBar view={mine.data} /> : null}
      {mine.data ? <p className="small">{usedSays(mine.data.week)} {spentSays(mine.data.week)} <Link to="/watches?view=ready">Open Ready for you</Link></p> : null}
      {rules.isError ? <p className="error" role="alert">{serviceErrorMessage(rules.error)}</p> : null}
      <section aria-label="What it may do">
        <h2>What it may do</h2>
        <dl className="agent__may">{MAY.map(([what, how]) => <div key={what}><dt>{what}</dt><dd>{how}</dd></div>)}</dl>
      </section>
      {rules.data ? <Switching rules={rules.data} manage={manage} onDone={refresh} /> : null}
      {rules.data ? <Limits key={JSON.stringify(rules.data.settings)} rules={rules.data} manage={manage} onDone={refresh} /> : null}
      {manage ? <Compared /> : null}
    </div>
  );
}

function Switching({ rules, manage, onDone }: { rules: AgentRules; manage: boolean; onDone: () => Promise<unknown> }) {
  const mode = useMutation({ mutationFn: (to: Mode) => agentApi.mode(to), onSettled: onDone });
  const pause = useMutation({ mutationFn: agentApi.pauseAll, onSettled: onDone });
  const installed = rules.enabled || rules.schedules_enabled;
  const waiting = rules.mode === "counting" && rules.ready_at && new Date(rules.ready_at) > new Date();
  const failed = mode.error ?? pause.error;
  return (
    <section aria-label="Switched on">
      <h2>For everyone: {MODES[rules.mode]}</h2>
      {installed ? null : <p className="msg__hint">Turned off in this install&apos;s configuration (agents.enabled and agents.schedules_enabled).</p>}
      {rules.trial ? (
        <p>
          While counting it would have made {rules.trial.jobs} jobs costing at most ${rules.trial.at_most_cost.toFixed(2)}, with {rules.trial.in_digest} changes left for the digest. It used no AI model.
        </p>
      ) : null}
      {waiting ? <p className="muted small">It can be started on {new Date(rules.ready_at!).toLocaleString()}, after one day of counting.</p> : null}
      {manage && installed ? (
        <div className="ready__actions">
          {rules.mode === "off" ? <Button variant="primary" pending={mode.isPending} onClick={() => mode.mutate("counting")}>Start one day of counting</Button> : null}
          {rules.mode === "counting" ? <Button variant="primary" disabled={Boolean(waiting)} pending={mode.isPending} onClick={() => mode.mutate("running")}>Let it run</Button> : null}
          {rules.mode !== "off" ? <Button pending={pause.isPending} onClick={() => pause.mutate(!rules.paused)}>{rules.paused ? "Resume for everyone" : "Pause for everyone"}</Button> : null}
          {rules.mode !== "off" ? <Button variant="ghost" disabled={mode.isPending} onClick={() => mode.mutate("off")}>Switch off</Button> : null}
        </div>
      ) : null}
      {failed ? <p className="error" role="alert">{serviceErrorMessage(failed)}</p> : null}
    </section>
  );
}

function Limits({ rules, manage, onDone }: { rules: AgentRules; manage: boolean; onDone: () => Promise<unknown> }) {
  const shown = LIMITS.filter((limit) => typeof rules.settings[limit.name] === "number");
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(shown.map((limit) => [limit.name, String(rules.settings[limit.name])])));
  const changed = Object.fromEntries(shown.filter((limit) => values[limit.name].trim() && Number(values[limit.name]) !== rules.settings[limit.name]).map((limit) => [limit.name, Number(values[limit.name])]));
  const save = useMutation({ mutationFn: () => agentApi.change(changed), onSuccess: onDone });
  return (
    <section aria-label="Limits">
      <h2>Limits</h2>
      <form
        className="agent__limits"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        {shown.map((limit) => (
          <Field key={limit.name} label={limit.label}>
            <TextInput type="number" min={0} step="any" disabled={!manage} value={values[limit.name]} onChange={(event) => setValues({ ...values, [limit.name]: event.target.value })} />
          </Field>
        ))}
        {manage ? <Button type="submit" variant="primary" disabled={!Object.keys(changed).length} pending={save.isPending}>Save limits</Button> : null}
      </form>
      {save.isError ? <p className="error" role="alert">{serviceErrorMessage(save.error)}</p> : null}
    </section>
  );
}

function Compared() {
  const found = useQuery({ queryKey: ["agent-comparison"], queryFn: agentApi.comparison });
  if (!found.data) return null;
  return (
    <section aria-label="Does it help">
      <h2>Does it help?</h2>
      <p className="muted small">One item in ten is held back without anyone seeing it. If people do the held-back work themselves as often, the agent is not helping. Last {found.data.days} days.</p>
      {found.data.kinds.length ? (
        <ul className="ready__list">
          {found.data.kinds.map((kind) => (
            <li key={kind.kind} className="ready__item">
              <p className="ready__title">{kind.label}</p>
              <p>Shown: done {kind.shown_done} of {kind.shown} ({share(kind.shown_done, kind.shown)}). Held back: done anyway {kind.held_back_done} of {kind.held_back} ({share(kind.held_back_done, kind.held_back)}).</p>
              <p className="muted small">{outcomeSays(kind.outcomes)}</p>
            </li>
          ))}
        </ul>
      ) : <p className="muted">Nothing to compare yet.</p>}
    </section>
  );
}
