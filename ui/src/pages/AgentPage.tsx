import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { inBase, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { AgentAnswer } from "../agent/AgentAnswer";
import { AgentComposer } from "../agent/AgentComposer";
import { ReplyParts } from "../agent/ReplyParts";
import { Aim } from "../agent/aim";
import { settled, type Part, type Reply } from "../agent/talkModel";
import { agent, useAgent } from "../agent/workspaceStore";
import { AgentSession } from "../agent/AgentSession";
import { ApprovalsView, ApprovalView, WaitingLink } from "../session/ApprovalsView";
import { LevelsView } from "../session/LevelsView";
import { SessionsView } from "../session/SessionsView";
import { STEP_LABELS } from "../chat/ChatPanel";
import { Button } from "../components/form";
import { localZone } from "../schedules/model";
import "../agent/agent.css";

const TRY = ["Show my knowledge bases", "What's ready?", "Show my tasks", "Most used sources", "What can you do?"];

const REACHES = [
  ["/agent?view=levels", "Abilities"],
  ["/schedules", "Schedules"],
  ["/agent?view=sessions", "Spend and history"],
] as const;

export function AgentPage() {
  const [params, setParams] = useSearchParams();
  const { id: session, turns, busy, steps, preview } = useAgent();
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, staleTime: 30_000, retry: false });
  const count = list.data?.knowledge_bases.filter((entry) => entry.lifecycle === "active").length ?? 0;
  const newest = turns[turns.length - 1];
  const ends = useRef(new Map<string, HTMLDivElement>());
  const aimed = useMemo(() => ({ scope: "workspace" as const, knowledgeBase: "", session }), [session]);
  const show = (id: string) => ends.current.get(id)?.scrollIntoView({ block: "start" });

  useEffect(() => agent.resume(), []);
  useEffect(() => {
    const said = params.get("say");
    if (said === null) return;
    agent.draft(said);
    setParams({}, { replace: true });
  }, [params]);
  useEffect(() => {
    if (newest) show(newest.id);
  }, [newest?.id, Boolean(newest?.answer || newest?.talk || newest?.error)]);

  const approval = params.get("approval");
  if (approval) return <ApprovalView key={approval} id={approval} />;
  if (params.get("view") === "approvals") return <ApprovalsView />;
  if (params.get("view") === "sessions") return <SessionsView />;
  if (params.get("view") === "levels") return <LevelsView />;
  if (params.get("view") === "settings") return <Navigate to="/schedules?view=agent" replace />;
  const say = (text: string) => agent.say(text);
  const last = steps[steps.length - 1];
  return (
    <Aim.Provider value={aimed}>
      <div className="chat agentpage">
        <header className="agentpage__head">
          <div>
            <h1>Agent</h1>
            <p className="muted small">Works in all {count > 1 ? `${count} ` : ""}knowledge bases you can open</p>
          </div>
          {turns.length ? <Button size="small" onClick={agent.clear}>New conversation</Button> : null}
        </header>
        <nav className="agentpage__links" aria-label="Your agent">
          {REACHES.map(([to, label]) => <Link key={to} to={to}>{label}</Link>)}
          <WaitingLink />
        </nav>
        <div className="chat__scroll">
          {turns.length ? null : <Opening onSay={say} />}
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
              <div className="msg msg--user"><div className="msg__bubble">{turn.question}</div></div>
              {turn.error ? (
                <div className="msg">
                  <div className="banner banner--error" role="alert">{turn.error}</div>
                  {turn.id === newest?.id ? (
                    <Button size="small" disabled={Boolean(busy)} onClick={() => say(turn.question)}>Try again</Button>
                  ) : null}
                </div>
              ) : turn.talk ? (
                <div className="msg talk__reply">
                  <ReplyParts
                    parts={turn.talk.parts}
                    onShown={turn.id === newest?.id ? () => show(turn.id) : undefined}
                    onSay={say}
                    onAsk={(text, knowledgeBase) => agent.say(text, true, knowledgeBase)}
                    onSettled={(at, parts) => agent.settle(turn.id, at, parts)}
                  />
                  {turn.id === newest?.id ? (
                    <p className="talk__instead"><Button variant="ghost" size="small" disabled={Boolean(busy)} onClick={() => agent.say(turn.question, true)}>Ask it as a question instead</Button></p>
                  ) : null}
                </div>
              ) : turn.answer ? (
                <AgentAnswer answer={turn.answer} onSay={say} />
              ) : (
                <div className="msg" role="status">
                  <span className="thinking"><span className="spinner" /> {last ? (STEP_LABELS[last.name] ?? last.name) : "Reading what you want…"}</span>
                  {preview ? <div className="msg__bubble agentpage__preview"><small>Draft answer · checking citations</small><div>{preview}</div></div> : null}
                </div>
              )}
            </div>
          ))}
        </div>
        <AgentComposer busy={Boolean(busy)} />
        <AgentSession id={session} turns={turns} />
      </div>
    </Aim.Provider>
  );
}

function Opening({ onSay }: { onSay: (text: string) => void }) {
  const [parts, setParts] = useState<Part[] | null>(null);
  useQuery({
    queryKey: ["prepared", "agent-opening"],
    queryFn: async () => {
      const reply = await inBase("", () =>
        request<Reply>("/agent/talk", { method: "POST", body: JSON.stringify({ tz: localZone(), scope: "workspace" }) }),
      );
      setParts(reply.parts);
      return reply;
    },
    retry: false,
  });
  return (
    <div className="agentpage__open">
      <h2>What should I do?</h2>
      <p className="muted">Ask about anything in your knowledge bases, or tell me what to change. I show you each change before I make it.</p>
      <div className="talk__choices" role="group" aria-label="You can say">
        {TRY.map((said) => <Button key={said} size="small" onClick={() => onSay(said)}>{said}</Button>)}
      </div>
      {parts?.length ? (
        <div className="talk__reply">
          <ReplyParts parts={parts} onSay={onSay} onAsk={(text, knowledgeBase) => agent.say(text, true, knowledgeBase)} onSettled={(at, made) => setParts((held) => settled(held ?? [], at, made))} />
        </div>
      ) : null}
    </div>
  );
}
