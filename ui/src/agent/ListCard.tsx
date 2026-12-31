import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../api/client";
import { timeSays } from "../chat/speedModel";
import { Button, serviceErrorMessage } from "../components/form";
import { SaveAsSet } from "../sets/SaveAsSet";
import "../learning/learning.css";
import "./list.css";
import { listsApi, type Change } from "./listApi";
import {
  STATE_SAYS,
  againSays,
  isBad,
  isGoing,
  markOf,
  notesOf,
  pressNote,
  pressesOf,
  progressSays,
  settledSteps,
  touchedIn,
  waits,
  type ListStep,
  type StepList,
} from "./listModel";
import { markTouched } from "./pageStore";

const EVERY = 1_000;
const OWN = "agent-list";

export function ListCard({ shown, onSaid, onMoved }: { shown: StepList; onSaid?: string; onMoved?: (now: StepList) => void }) {
  const client = useQueryClient();
  const [id, setId] = useState(shown.id);
  const held = useQuery({
    queryKey: [OWN, id],
    queryFn: () => listsApi.read(id),
    initialData: id === shown.id ? shown : undefined,
    initialDataUpdatedAt: 0,
    retry: false,
    refetchInterval: (query) => (query.state.data?.state === "working" ? EVERY : false),
  });
  const list = held.data ?? shown;
  const [said, setSaid] = useState("");
  const change = useMutation({
    mutationFn: (body: Change) => listsApi.change(id, body),
    onSuccess: (now, body) => {
      client.setQueryData([OWN, now.id], now);
      setSaid(body.do === "undo" ? (now.says ?? "") : "");
      setId(now.id);
    },
    onError: (failure) => {
      if (failure instanceof ApiError && failure.status === 409) void held.refetch();
    },
  });

  const before = useRef<StepList | null>(null);
  const settled = settledSteps(list);
  useEffect(() => {
    const was = before.current;
    before.current = list;
    if (!was) return;
    if (settledSteps(was) !== settled || was.state !== list.state || was.id !== list.id) {
      const touched = touchedIn(was, list);
      void client.invalidateQueries({ predicate: (query) => query.queryKey[0] !== OWN }).then(() => markTouched(touched));
      onMoved?.(list);
    }
  }, [list, settled]);

  const { main, label, apart } = pressesOf(list);
  const danger = list.steps.some((one) => one.danger && waits(one));
  const progress = progressSays(list);
  const fresh = list.state === "waiting" && settled === 0;
  const note = list.state === "waiting" ? pressNote(list) : "";
  const act = (body: Change) => change.mutate(body);
  const doing = change.isPending ? change.variables : null;
  return (
    <section className={`fixcard steplist${danger && !main.length ? " fixcard--danger" : ""}`} aria-label={list.title}>
      <div className="steplist__head">
        {list.steps.length === 1 && list.steps[0].title === list.title ? null : <h2>{list.title}</h2>}
        {progress ? <p className="muted small" role="status">{progress}</p> : null}
      </div>
      {onSaid ? <p className="muted small">{onSaid}</p> : null}
      <ol className="steplist__steps">
        {list.steps.map((step) => (
          <StepRow
            key={step.n}
            step={step}
            busy={change.isPending}
            pressing={doing?.do === "press" && doing.steps?.length === 1 && doing.steps[0] === step.n}
            own={apart.includes(step) && list.can_stop}
            onPress={() => act({ do: "press", steps: [step.n], approval: list.approval })}
            onFix={(values) => act({ do: "fix", step: step.n, values })}
          />
        ))}
      </ol>
      {note ? <p className="muted small">{note}</p> : null}
      {said ? <p role="status">{said}</p> : null}
      {change.isError ? <p className="error" role="alert">{serviceErrorMessage(change.error)}</p> : null}
      {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
      <div className="fixcard__actions">
        {main.length && list.can_stop ? (
          <Button variant="primary" pending={doing?.do === "press" && doing.steps?.length !== 1} disabled={change.isPending} onClick={() => act({ do: "press", steps: main, approval: list.approval })}>{label}</Button>
        ) : null}
        {list.state === "working" ? <Button disabled={change.isPending} pending={doing?.do === "stop"} onClick={() => act({ do: "stop" })}>Stop</Button> : null}
        {list.state === "waiting" ? <Button disabled={change.isPending} pending={doing?.do === "decline"} onClick={() => act({ do: "decline" })}>{fresh ? "Cancel" : "Leave the rest"}</Button> : null}
        {list.can_go_on ? <Button variant="primary" disabled={change.isPending} pending={doing?.do === "go_on"} onClick={() => act({ do: "go_on" })}>{againSays(list)}</Button> : null}
        {list.can_undo && list.state !== "working" ? <Button disabled={change.isPending} pending={doing?.do === "undo"} onClick={() => act({ do: "undo" })}>Undo all</Button> : null}
        {list.set ? null : <SaveAsSet list={list.id} />}
      </div>
    </section>
  );
}

function StepRow({ step, own, busy, pressing, onPress, onFix }: {
  step: ListStep;
  own: boolean;
  busy: boolean;
  pressing: boolean;
  onPress: () => void;
  onFix: (values: Record<string, unknown>) => void;
}) {
  const notes = notesOf(step);
  const going = isGoing(step);
  const over = !waits(step) && step.state !== "ready" && !going;
  const told = step.error ?? step.says ?? step.share;
  return (
    <li className={`steplist__step steplist__step--${isBad(step) ? "bad" : step.state}`}>
      <span className="steplist__mark" aria-hidden="true">{going ? <span className="spinner" /> : markOf(step)}</span>
      <div className="steplist__body">
        <p className="steplist__title">
          <span className="visually-hidden">{step.state === "ready" ? `Step ${step.n}: ` : `Step ${step.n}, ${STATE_SAYS[step.state].toLowerCase()}: `}</span>
          <strong>{step.title}</strong>
          {step.ms != null ? <span className="muted small"> {timeSays(step.ms)}</span> : null}
          {step.knowledge_base_name ? <span className="muted small"> in {step.knowledge_base_name}</span> : null}
        </p>
        {notes.length ? <p className="muted small">{notes.join(" · ")}</p> : null}
        {told ? <p className={isBad(step) ? "error" : ""}>{told}</p> : null}
        {step.changed ? <p className="fixcard__warning">{step.changed}</p> : null}
        {step.problem ? <p>{step.problem}</p> : null}
        {step.options?.length ? (
          <div className="talk__choices">
            {step.options.map((one) => <Button key={one.label} size="small" disabled={busy} onClick={() => onFix(one.values)}>{one.label}</Button>)}
          </div>
        ) : null}
        {over ? null : (
          <>
            {step.later ? <p className="muted small">{step.later}</p> : null}
            {step.rows.length ? (
              <dl className="fixcard__rows">
                {step.rows.map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}
              </dl>
            ) : null}
            {step.items?.length ? (
              <ol className="fixcard__items steplist__items">
                {step.items.map((item) => (
                  <li key={item.address}>
                    {item.title ? <strong>{item.title}</strong> : null}
                    <span>{item.address}</span>
                    {item.why ? <span className="muted">{item.why}</span> : null}
                  </li>
                ))}
              </ol>
            ) : null}
            {step.total && step.total > (step.items?.length ?? 0) ? <p className="muted small">{step.total.toLocaleString("en-US")} in all.</p> : null}
            {step.warnings.map((warning) => <p key={warning} className="fixcard__warning">{warning}</p>)}
          </>
        )}
        {own ? <div><Button size="small" variant={step.danger ? "danger" : "secondary"} disabled={busy} pending={pressing} onClick={onPress}>{step.confirm || "Do it"}</Button></div> : null}
      </div>
    </li>
  );
}
