import { useEffect, useRef } from "react";
import type { FoundPassages } from "../api/types";
import { STEP_LABELS } from "../chat/ChatPanel";
import { PassagesFound } from "../chat/SpeedLedger";
import { Button } from "../components/form";
import type { ChatTurn, Told } from "../state/session";
import { AgentAnswer } from "./AgentAnswer";
import { ReplyParts } from "./ReplyParts";
import { agent, useAgent } from "./workspaceStore";

function inOne(names: string[]): string {
  return names.length > 3 ? `the ${names.length} you picked` : names.join(", ");
}

export function Turns() {
  const { turns, busy, steps, planned, preview, found } = useAgent();
  const newest = turns[turns.length - 1];
  const ends = useRef(new Map<string, HTMLDivElement>());
  const show = (id: string) => ends.current.get(id)?.scrollIntoView({ block: "start" });
  useEffect(() => {
    if (newest) show(newest.id);
  }, [newest?.id, Boolean(newest?.answer || newest?.talk || newest?.error)]);
  const last = steps[steps.length - 1];
  return (
    <>
      {turns.map((turn) => (
        <div
          key={turn.id}
          data-turn={turn.question}
          data-jump={turn.question}
          ref={(element) => {
            if (element) ends.current.set(turn.id, element);
            else ends.current.delete(turn.id);
          }}
        >
          {turn.about ? <p className="talk__about">{turn.about}</p> : null}
          <div className="msg msg--user"><div className="msg__bubble">{turn.question}</div></div>
          <Said
            turn={turn}
            newest={turn.id === newest?.id}
            busy={Boolean(busy)}
            doing={last ? (STEP_LABELS[last.name] ?? last.name) : "Reading what you want…"}
            planned={turn.id === busy ? planned : []}
            preview={turn.id === busy ? preview : ""}
            found={turn.id === busy ? found : null}
            onShown={turn.id === newest?.id ? () => show(turn.id) : undefined}
          />
        </div>
      ))}
    </>
  );
}

function Said({ turn, newest, busy, doing, planned, preview, found, onShown }: {
  turn: ChatTurn;
  newest: boolean;
  busy: boolean;
  doing: string;
  planned: string[];
  preview: string;
  found: FoundPassages | null;
  onShown?: () => void;
}) {
  const { told, about } = turn;
  const page = told?.page;
  const say = (text: string, more: Told = {}) => agent.say(text, { page, ...more }, about);
  if (turn.error) {
    return (
      <div className="msg">
        <div className="banner banner--error" role="alert">{turn.error}</div>
        {newest ? <Button size="small" disabled={busy} onClick={() => agent.say(turn.question, told, about)}>Try again</Button> : null}
      </div>
    );
  }
  if (turn.talk) {
    return (
      <div className="msg talk__reply">
        <ReplyParts
          parts={turn.talk.parts}
          onShown={onShown}
          onSay={(text) => say(text)}
          onAsk={(text, knowledgeBase) => say(text, { straight: true, only: knowledgeBase })}
          onSettled={(at, parts) => agent.settle(turn.id, at, parts)}
        />
        {newest && !told?.steps && !told?.set ? (
          <p className="talk__instead"><Button variant="ghost" size="small" disabled={busy} onClick={() => say(turn.question, { straight: true })}>Ask it as a question instead</Button></p>
        ) : null}
      </div>
    );
  }
  if (turn.answer) {
    const { narrowed } = turn;
    return (
      <>
        <AgentAnswer answer={turn.answer} onSay={(text) => say(text)} />
        {narrowed ? (
          <p className="talk__narrowed">
            <span className="muted small">I looked only in {inOne(narrowed.names)}.</span>
            <Button size="small" disabled={busy} onClick={() => say(narrowed.wider)}>Ask the whole knowledge base</Button>
          </p>
        ) : null}
      </>
    );
  }
  return (
    <div className="msg" role="status">
      <span className="thinking"><span className="spinner" /> {planned.length ? "Planning the rest…" : doing}</span>
      {planned.length ? <ol className="talk__planned" aria-label="Steps so far">{planned.map((says, at) => <li key={at}>{says}</li>)}</ol> : null}
      {preview ? <div className="msg__bubble agentpage__preview"><small>Draft answer · checking citations</small><div>{preview}</div></div> : null}
      <PassagesFound found={found} />
    </div>
  );
}
