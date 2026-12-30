import { Suspense, lazy, useEffect, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { AnswerText } from "../schedules/AnswerText";
import { CheckCard } from "../schedules/CheckCard";
import { RunRow, TaskRow } from "../schedules/TaskRow";
import { schedulesApi, type Task } from "../schedules/api";
import { Button } from "../components/form";
import { FindingRow } from "../findings/FindingsPanel";
import { PreparedCard } from "../watches/ReadyForYou";
import { ActionCard } from "../learning/ActionCard";
import { StepDone } from "../session/StepDone";
import { CorrectionCard, CorrectionSaved } from "../learning/CorrectionCard";
import "../watches/ready.css";
import "./agent.css";
import { Aim, useAim } from "./aim";
import { tagged, whereOf } from "./workspaceModel";
import { settledSays, type LogEntry, type Part } from "./talkModel";
import { fromPart, isList, movedTo } from "./listModel";

const ListCard = lazy(() => import("./ListCard").then((module) => ({ default: module.ListCard })));
const SetsPart = lazy(() => import("../sets/SetsPart").then((module) => ({ default: module.SetsPart })));

interface Doing {
  onSay: (text: string) => void;
  onAsk: (text: string, knowledgeBase?: string) => void;
  onSettled: (at: number, parts: Part[]) => void;
}

const DECIDED = { confirm: "Confirmed. Other agents can use it now.", reject: "Rejected. The agent can read why.", flag: "Flagged." };

export function ReplyParts({ parts, onSay, onAsk, onSettled, onShown }: { parts: Part[]; onShown?: () => void } & Doing) {
  useEffect(() => {
    onShown?.();
  }, []);
  return <>{parts.map((part, at) => <PlacedPart key={at} part={part} at={at} onSay={onSay} onAsk={onAsk} onSettled={onSettled} />)}</>;
}

function PlacedPart({ part, at, onSay, onAsk, onSettled }: { part: Part; at: number } & Doing) {
  const { scope, session } = useAim();
  const knowledgeBase = part.knowledge_base;
  const aimed = useMemo(() => ({ scope, knowledgeBase, session }), [scope, knowledgeBase, session]);
  const where = whereOf(part);
  const one = (
    <OnePart
      part={part}
      at={at}
      onSay={onSay}
      onAsk={(text) => onAsk(text, knowledgeBase)}
      onSettled={(index, made) => onSettled(index, tagged(part, made))}
    />
  );
  if (!knowledgeBase) return one;
  return (
    <Aim.Provider value={aimed}>
      <div className="talk__placed">
        {where ? <p className="talk__where">In <strong>{where}</strong></p> : null}
        {one}
      </div>
    </Aim.Provider>
  );
}

function OnePart({ part, at, onSay, onAsk, onSettled }: { part: Part; at: number } & Doing) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { open } = useAim();
  const settle = (text: string, ...more: Part[]) => {
    onSettled(at, text ? [{ type: "text", text, tone: "note" }, ...more] : more);
    void client.invalidateQueries({ queryKey: ["prepared"] });
  };
  switch (part.type) {
    case "text":
      return <div className={`talk__text talk__text--${part.tone}`} role={part.tone === "problem" ? "alert" : undefined}><AnswerText answer={part.text} citations={[]} /></div>;
    case "facts":
      return (
        <section className="talk__facts" aria-label={part.title}>
          <dl>{part.rows.map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}</dl>
        </section>
      );
    case "item":
      return <ul className="ready__list"><PreparedCard item={part.item} chosen={false} onDone={() => undefined} onSettled={(action) => settle(settledSays(part.item.title, action))} /></ul>;
    case "log":
      return <Log title={part.title} lines={part.lines} />;
    case "task":
      return <ul className="tasks__list"><LiveTask task={part.task} /></ul>;
    case "card":
      return <CheckCard text={part.ask} workspace={part.workspace} onSaved={(task) => settle("Saved. It starts by itself at the time below.", { type: "task", task }, { type: "link", label: "See it on Scheduled", to: "/schedules" })} onClose={() => settle("Cancelled. Nothing was saved.")} onAnswerNow={() => onAsk(part.ask)} />;
    case "result":
      return (
        <section className="tasks__item" aria-label={`Result of ${part.task.task}`}>
          <p className="tasks__name">{part.task.task}</p>
          <ol className="tasks__runs"><RunRow run={part.run} zone={part.task.rule.tz} schedule={part.task.id} /></ol>
        </section>
      );
    case "finding":
      return <ul className="findings__list"><FindingRow finding={part.finding} canReview={part.can_review} onSettled={(choice) => settle(DECIDED[choice])} /></ul>;
    case "choices":
      return <div className="talk__choices">{part.options.map((option) => <Button key={option.say} size="small" onClick={() => onSay(option.say)}>{option.label}</Button>)}</div>;
    case "sets":
      return <Suspense fallback={null}><SetsPart sets={part.sets} onSay={onSay} /></Suspense>;
    case "action":
      if (isList(part)) {
        return <Suspense fallback={null}><ListCard shown={fromPart(part)} onMoved={(now) => onSettled(at, [{ ...part, ...movedTo(now) }])} /></Suspense>;
      }
      return (
        <ActionCard
          part={part}
          onSay={onSay}
          onClose={() => settle("Cancelled. Nothing was changed.")}
          onDone={(done) => settle(
            done.step ? "" : done.says,
            ...(done.step ? [{ type: "done" as const, title: part.title, says: done.says, step: done.step, can_undo: done.can_undo }] : []),
            ...(done.open ? [{ type: "open_kb" as const, id: done.open }] : []),
            ...(done.parts ?? []),
            ...(done.undo && !(done.step && done.can_undo) ? [{ type: "choices" as const, options: [{ label: "Undo", say: done.undo }] }] : []),
          )}
        />
      );
    case "done":
      return <StepDone title={part.title} says={part.says} step={part.step} canUndo={part.can_undo} />;
    case "correction":
      return <CorrectionCard draft={part} onSaved={(made) => onSettled(at, [{ type: "corrected", made }])} onClose={() => settle("Cancelled. Nothing was corrected.")} />;
    case "corrected":
      return <CorrectionSaved made={part.made} onAskAgain={part.made.question ? () => onAsk(part.made.question!) : undefined} />;
    case "open_kb":
      return <p className="talk__link"><Button size="small" onClick={() => { open(part.id); navigate("/"); }}>Open it</Button></p>;
    case "link":
      return <p className="talk__link"><Link to={part.to} onClick={() => open()}>{part.label}</Link></p>;
    default:
      return null;
  }
}

function LiveTask({ task }: { task: Task }) {
  const { knowledgeBase, at } = useAim();
  const held = useQuery({ queryKey: knowledgeBase ? ["schedules", "in", knowledgeBase] : ["schedules"], queryFn: () => at(schedulesApi.list) });
  const now = held.data ? held.data.schedules.find((one) => one.id === task.id) : task;
  return now ? <TaskRow task={now} /> : <li className="muted small">{task.task}: this task was deleted.</li>;
}

function Log({ title, lines }: { title: string; lines: LogEntry[] }) {
  return (
    <div className="talk__table">
      <table>
        <caption>{title}</caption>
        <thead><tr><th scope="col">What</th><th scope="col">Changes</th><th scope="col">Why it waited</th></tr></thead>
        <tbody>
          {lines.map((line) => (
            <tr key={`${line.day}/${line.label}`}>
              <td>{line.label}{line.examples.length ? <span className="muted small"> {line.examples.join(", ")}</span> : null}</td>
              <td>{line.changes}</td>
              <td>{line.why}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
