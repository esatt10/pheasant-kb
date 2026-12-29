import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Field, TextInput, serviceErrorMessage } from "../components/form";
import { sessionsApi } from "./records";
import { actionsByArea } from "./recordsModel";
import "./session.css";

export function LevelsView() {
  const [about, setAbout] = useState("");
  const held = useQuery({ queryKey: ["agent-actions"], queryFn: sessionsApi.actions, staleTime: 300_000 });
  const areas = actionsByArea(held.data?.actions ?? [], about);
  return (
    <div className="page sessions">
      <header className="page__header">
        <div>
          <h1>What the agent may do</h1>
          <p className="muted">It has your rights and no more. Levels 1 to 3 are done when you ask. Levels 4 and 5 always wait for your press.</p>
        </div>
        <Link className="btn btn--small" to="/agent">Back to the agent</Link>
      </header>
      {held.isError ? <p className="error" role="alert">{serviceErrorMessage(held.error)}</p> : null}
      <ol className="levels__key">{(held.data?.levels ?? []).map((one) => <li key={one.level}>{one.says}</li>)}</ol>
      <Field label="Find an action"><TextInput type="search" value={about} onChange={(event) => setAbout(event.target.value)} placeholder="For example: schedule" /></Field>
      {held.data && !areas.length ? <p className="muted">Nothing matches.</p> : null}
      {areas.map(([area, actions]) => (
        <section key={area} aria-label={area}>
          <h2>{area}</h2>
          <ul className="levels">
            {actions.map((one) => (
              <li key={one.name}>
                <p>{one.does}{one.example ? <span className="muted"> Say: “{one.example}”</span> : null}</p>
                <p className="small muted">
                  Level {one.level}. {one.allowed ? "You may do this." : `You cannot do this. It needs the right ${one.right}.`}
                  {one.undo ? ` Undo: ${one.undo}.` : ""}
                  {one.cost ? ` Cost: ${one.cost}.` : ""}
                </p>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
