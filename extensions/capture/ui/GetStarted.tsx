import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { CopyLine } from "@pheasant/ui/components/CopyLine";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { useSession } from "@pheasant/ui/state/session";
import { captureApi } from "./api";
import { guideOpen, stepBadge, stepOpen, type HubTab } from "./model";
import type { CaptureGuide, GuideQuestion, GuideStep, UnreadPages } from "./types";

const STORED = "pheasant.capture-guide";

function stored(): string | null {
  try {
    return localStorage.getItem(STORED);
  } catch {
    return null;
  }
}

function store(value: string): void {
  try {
    localStorage.setItem(STORED, value);
  } catch {
    return;
  }
}

export function GetStarted({ guide, tab }: { guide: CaptureGuide; tab: HubTab }) {
  const [open, setOpen] = useState(() => guideOpen(guide, stored()));
  const done = guide.steps.filter((step) => step.done).length;
  const questions = guide.questions.filter((question) => question.area === tab);
  return (
    <section className="capture-guide" aria-label="Get started">
      <div className="capture-guide__head">
        <h2>Get started</h2>
        <span className="muted small">
          {done} of {guide.steps.length} set up
        </span>
        <Button
          size="small"
          variant="ghost"
          aria-expanded={open}
          aria-controls="capture-guide-body"
          onClick={() => {
            store(open ? "closed" : "open");
            setOpen(!open);
          }}
        >
          {open ? "Hide" : "Show"}
        </Button>
      </div>
      {open ? (
        <div id="capture-guide-body">
          <ol className="capture-guide__steps">
            {guide.steps.map((step) => (
              <Step key={`${step.id}:${tab}`} step={step} open={!guide.signed_in || stepOpen(step, tab, guide.steps)} />
            ))}
          </ol>
          {questions.length ? <Questions questions={questions} /> : null}
        </div>
      ) : null}
    </section>
  );
}

function Step({ step, open }: { step: GuideStep; open: boolean }) {
  const tone = step.done ? "done" : step.available ? "todo" : "off";
  return (
    <li>
      <details className="capture-step" open={open}>
        <summary>
          <span className={`capture-step__badge capture-step__badge--${tone}`}>{stepBadge(step)}</span>
          <span className="capture-step__title">{step.title}</span>
        </summary>
        <div className="capture-step__body">
          <p>{step.state}</p>
          {step.done ? null : <p>{step.action}</p>}
          {step.done
            ? null
            : step.commands.map((entry) => (
                <div key={entry.label} className="capture-step__command">
                  <span className="small muted">{entry.label}</span>
                  <CopyLine command={entry.command} />
                </div>
              ))}
          {step.id === "sign_in" && step.link ? (
            <a className="btn btn--small" href={step.link}>
              Sign in
            </a>
          ) : null}
        </div>
      </details>
    </li>
  );
}

function Questions({ questions }: { questions: GuideQuestion[] }) {
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const [copied, setCopied] = useState("");
  const use = async (question: GuideQuestion) => {
    if (question.where === "ask") {
      dispatch({ type: "set-draft", text: question.text });
      navigate("/");
      return;
    }
    try {
      await navigator.clipboard.writeText(question.text);
      setCopied(question.text);
    } catch {
      setCopied("");
    }
  };
  return (
    <div className="capture-guide__questions">
      <h3>What to ask</h3>
      <ul>
        {questions.map((question) => (
          <li key={question.text}>
            <span className="capture-guide__question">{question.text}</span>
            {question.ready ? (
              <Button size="small" variant="ghost" onClick={() => void use(question)}>
                {question.where === "ask" ? "Try in Ask" : copied === question.text ? "Copied" : "Copy for your agent"}
              </Button>
            ) : (
              <span className="small muted">
                {question.where === "ask" ? "Works once a page is kept" : "Works once your agent has searched"}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function UnreadNotes({ groups }: { groups: UnreadPages[] }) {
  const queryClient = useQueryClient();
  const again = useMutation({
    mutationFn: captureApi.askAgain,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["capture-guide"] }),
  });
  if (!groups.length) return null;
  return (
    <section className="capture-unread" aria-label="Pages your sources could not read">
      <h2>Pages your sources could not read</h2>
      <p className="small muted">
        These sites refuse the region but may open for you. With the extension connected, open it and choose Review.
      </p>
      <ul>
        {groups.map((group) => (
          <li key={group.source}>
            <span>
              <strong>{group.source}</strong>: {group.pages} {group.pages === 1 ? "page" : "pages"} on {group.sites}{" "}
              {group.sites === 1 ? "site" : "sites"}. {group.why}.
            </span>
            {group.waiting > 0 ? (
              <Link className="btn btn--small" to="/activity">
                Decide in Activity
              </Link>
            ) : group.can_dismiss ? (
              <Button size="small" pending={again.isPending} onClick={() => again.mutate(group.source)}>
                Ask again
              </Button>
            ) : (
              <span className="small muted">Set aside</span>
            )}
          </li>
        ))}
      </ul>
      {again.isError ? <p className="error">{serviceErrorMessage(again.error, "The pages were not reopened.")}</p> : null}
    </section>
  );
}
