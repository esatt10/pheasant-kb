import type { ReactNode } from "react";
import { mayNotSay, needsSays, stepNotes, stepSays, whoseSays, type ActionSet } from "./model";
import "./sets.css";

export function SetCard({ held, children }: { held: ActionSet; children?: ReactNode }) {
  const needs = needsSays(held);
  const may = mayNotSay(held);
  return (
    <li className="setcard" data-item={`set/${held.id}`}>
      <div>
        <h3>{held.name}</h3>
        <p className="muted small">{whoseSays(held)}{held.runs ? `. Run ${held.runs} ${held.runs === 1 ? "time" : "times"}` : ""}</p>
      </div>
      {held.about ? <p>{held.about}</p> : null}
      <ol className="setcard__steps">
        {held.steps.map((step) => (
          <li key={step.n}>
            {stepSays(step)}
            {stepNotes(step) ? <span className="muted small"> {stepNotes(step)}</span> : null}
          </li>
        ))}
      </ol>
      {needs ? <p className="muted small">{needs}</p> : null}
      {held.problem ? <p className="fixcard__warning">{held.problem} Open it and save it again.</p> : null}
      {may ? <p className="fixcard__warning">{may}</p> : null}
      {children ? <div className="fixcard__actions">{children}</div> : null}
    </li>
  );
}
