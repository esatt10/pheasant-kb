import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button, Field, TextArea, serviceErrorMessage } from "../components/form";
import { findingsApi } from "./api";
import { PageLinks } from "./PageLinks";
import "./findings.css";

export function BriefPreview() {
  const [task, setTask] = useState("");
  const [exact, setExact] = useState(false);
  const brief = useMutation({ mutationFn: () => findingsApi.brief(task) });
  const told = brief.data;
  return (
    <section className="findings" aria-label="What agents are told">
      <p className="muted">
        An agent that starts on a task gets a short brief from this knowledge base. Type a task to see the one your
        agent would get now, with your access. No model writes it.
      </p>
      <form
        className="findings__form"
        onSubmit={(event) => {
          event.preventDefault();
          if (task.trim()) brief.mutate();
        }}
      >
        <Field label="The task">
          <TextArea rows={2} value={task} onChange={(event) => setTask(event.target.value)} placeholder="Fix the invoice rounding" />
        </Field>
        <div className="findings__actions">
          <Button type="submit" variant="primary" pending={brief.isPending} disabled={!task.trim()}>
            Show the brief
          </Button>
        </div>
      </form>
      {brief.isError ? <p className="error" role="alert">{serviceErrorMessage(brief.error)}</p> : null}
      {told ? (
        <div role="status" className="findings__brief">
          {told.items === 0 ? <p>The agent is told nothing: {told.reason}.</p> : null}
          {told.items > 0 ? (
            <Button size="small" aria-pressed={exact} onClick={() => setExact(!exact)}>
              {exact ? "Show as a list" : "Show the exact text"}
            </Button>
          ) : null}
          {told.items > 0 && exact ? <pre className="findings__exact">{told.text}</pre> : null}
          {told.items > 0 && !exact
            ? told.sections.map((section) => (
                <section key={section.title}>
                  <h3>{section.title}</h3>
                  <ul className="findings__list">
                    {section.items.map((item) => (
                      <li key={item.id} className="findings__item">
                        <p className="findings__text">{item.text}</p>
                        {item.why ? <p className="muted small">{item.why}</p> : null}
                        <PageLinks pages={item.cites} />
                      </li>
                    ))}
                  </ul>
                </section>
              ))
            : null}
          {told.left_out ? <p className="muted small">{told.left_out} more did not fit.</p> : null}
        </div>
      ) : null}
    </section>
  );
}
