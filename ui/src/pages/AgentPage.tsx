import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { inBase, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { AgentComposer } from "../agent/AgentComposer";
import { ReplyParts } from "../agent/ReplyParts";
import { Aim } from "../agent/aim";
import { early } from "../agent/earlyModel";
import { settled, type Part, type Reply } from "../agent/talkModel";
import { agent, useAgent } from "../agent/workspaceStore";
import { AgentSession } from "../agent/AgentSession";
import { Turns } from "../agent/Turns";
import { ApprovalsView, ApprovalView, WaitingLink } from "../session/ApprovalsView";
import { LevelsView } from "../session/LevelsView";
import { SessionsView } from "../session/SessionsView";
import { SetsView } from "../sets/SetsView";
import { Button } from "../components/form";
import { localZone } from "../schedules/model";
import "../agent/agent.css";

const TRY = ["Show my knowledge bases", "What's ready?", "Show my tasks", "Most used sources", "What can you do?"];

const REACHES = [
  ["/agent?view=sets", "Sets"],
  ["/agent?view=levels", "Abilities"],
  ["/schedules", "Schedules"],
  ["/agent?view=sessions", "Spend and history"],
] as const;

export function AgentPage() {
  const [params, setParams] = useSearchParams();
  const { id: session, turns, busy } = useAgent();
  const [corner, setCorner] = useState<HTMLElement | null>(null);
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, staleTime: 30_000, retry: false });
  const count = list.data?.knowledge_bases.filter((entry) => entry.lifecycle === "active").length ?? 0;
  const aimed = useMemo(() => ({ scope: "workspace" as const, knowledgeBase: "", session }), [session]);

  useEffect(() => agent.resume(), []);
  useEffect(() => {
    const said = params.get("say");
    if (said === null) return;
    agent.draft(said);
    setParams({}, { replace: true });
  }, [params]);

  const approval = params.get("approval");
  if (approval) return <ApprovalView key={approval} id={approval} />;
  if (params.get("view") === "approvals") return <ApprovalsView />;
  if (params.get("view") === "sessions") return <SessionsView />;
  if (params.get("view") === "sets") return <SetsView />;
  if (params.get("view") === "levels") return <LevelsView />;
  if (params.get("view") === "settings") return <Navigate to="/schedules?view=agent" replace />;
  const say = (text: string) => agent.say(text);
  return (
    <Aim.Provider value={aimed}>
      <div className="chat agentpage">
        <header className="agentpage__head">
          <div>
            <h1>Agent</h1>
            <p className="muted small">Works in all {count > 1 ? `${count} ` : ""}knowledge bases you can open</p>
          </div>
          <div className="agentpage__corner">
            {turns.length ? <Button size="small" onClick={agent.clear}>New conversation</Button> : null}
            <span ref={setCorner} />
          </div>
        </header>
        <nav className="agentpage__links" aria-label="Your agent">
          {REACHES.map(([to, label]) => <Link key={to} to={to}>{label}</Link>)}
          <WaitingLink />
        </nav>
        <div className="chat__scroll">
          {turns.length ? null : <Opening onSay={say} />}
          <Turns />
        </div>
        <AgentComposer busy={Boolean(busy)} />
        <AgentSession id={session} turns={turns} corner={corner} />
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
      early.seen(reply);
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
          <ReplyParts parts={parts} onSay={onSay} onAsk={(text, knowledgeBase) => agent.say(text, { straight: true, only: knowledgeBase })} onSettled={(at, made) => setParts((held) => settled(held ?? [], at, made))} />
        </div>
      ) : null}
    </div>
  );
}
