import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AnswerTurn, STEP_LABELS } from "../chat/ChatPanel";
import { Button, TextArea } from "../components/form";
import { useSessionId } from "../hooks/useSessionId";
import { preparedApi } from "../watches/api";
import { ReplyParts } from "./ReplyParts";
import { changesState, shownItems, type Turn } from "./talkModel";
import { clearTalk, drew, open, say, settle, stop, useTalk } from "./talkStore";

export function AgentTalk() {
  const talk = useTalk();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [draft, setDraft] = useState(() => params.get("say") ?? "");
  const [seen, setSeen] = useState<ReadonlySet<string>>(new Set());
  const box = useRef<HTMLTextAreaElement>(null);
  const last = useRef<HTMLDivElement>(null);
  const mine = useQuery({ queryKey: ["prepared"], queryFn: preparedApi.view, refetchInterval: 30_000 });
  const busy = talk.turns.some((turn) => turn.pending);
  const latest = talk.turns[talk.turns.length - 1];
  useEffect(() => void open(), [talk.conversation]);
  useEffect(() => {
    if (params.has("say")) {
      box.current?.focus();
      setParams({}, { replace: true });
    }
  }, []);
  useEffect(() => {
    if (talk.turns.length > 1) last.current?.scrollIntoView({ block: "start" });
  }, [latest?.id, latest?.pending]);
  const changed = () => {
    void client.invalidateQueries({ queryKey: ["prepared"] });
    void client.invalidateQueries({ queryKey: ["schedules"] });
  };
  const tell = async (text: string, asked = false) => {
    if (!text.trim() || busy) return;
    setDraft("");
    const reply = await say(text, asked);
    if (reply && changesState(reply.intent)) changed();
  };
  const shown = shownItems(talk.turns);
  const waiting = busy || !talk.turns.length ? [] : (mine.data?.ready ?? []).filter((item) => !shown.has(item.id) && !seen.has(item.id));
  return (
    <div className="chat talk">
      <div className="chat__scroll" aria-label="Conversation with the agent" role="log">
        {talk.turns.map((turn) => (
          <div key={turn.id} ref={turn === latest ? last : undefined} data-turn={turn.said ?? "opening"}>
            {turn.said ? <div className="msg msg--user"><div className="msg__bubble">{turn.said}</div></div> : null}
            <Said turn={turn} onTell={(text, asked) => void tell(text, asked)} />
          </div>
        ))}
        {waiting.length ? (
          <div className="talk__new" role="status">
            <Button size="small" variant="primary" onClick={() => { setSeen(new Set([...seen, ...waiting.map((item) => item.id)])); void tell("What's ready?"); }}>
              {waiting.length === 1 ? "Something new is ready" : `${waiting.length} new things are ready`}
            </Button>
          </div>
        ) : null}
      </div>
      <div className="chat__composer">
        <div className="talk__suggest" role="group" aria-label="Suggestions">
          {talk.suggestions.map((one) => <Button key={one.say} size="small" disabled={busy} onClick={() => void tell(one.say)}>{one.label}</Button>)}
          {talk.turns.length > 1 ? <Button size="small" variant="ghost" onClick={clearTalk}>New conversation</Button> : null}
        </div>
        <div className="composer">
          <TextArea plain
            ref={box}
            rows={1}
            value={draft}
            placeholder="Ask, or say what to do and when"
            aria-label="Message the agent"
            onChange={(event) => {
              setDraft(event.target.value);
              event.target.style.height = "auto";
              event.target.style.height = `${Math.min(event.target.scrollHeight, 160)}px`;
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void tell(draft);
              }
            }}
          />
          {busy ? (
            <Button variant="plain" className="composer__send composer__stop" onClick={stop} aria-label="Stop" title="Stop">■</Button>
          ) : (
            <Button variant="plain" className="composer__send" disabled={!draft.trim()} onClick={() => void tell(draft)} aria-label="Send" title="Send (Enter)">↑</Button>
          )}
        </div>
      </div>
    </div>
  );
}

function Said({ turn, onTell }: { turn: Turn; onTell: (text: string, asked?: boolean) => void }) {
  const navigate = useNavigate();
  const [sessionId] = useSessionId();
  if (turn.answer) {
    return (
      <AnswerTurn
        answer={turn.answer}
        drawn={turn.drawn ?? null}
        onDrawn={(drawn) => drew(turn.id, drawn)}
        onUpdated={() => undefined}
        onCitationClick={() => undefined}
        onAsk={(text) => onTell(text, true)}
        onOpened={() => navigate("/")}
        sessionId={sessionId}
        sourceName={null}
        answerId={turn.answerId ?? null}
        asked={turn.said ?? undefined}
      />
    );
  }
  return (
    <div className="msg talk__reply">
      {turn.error ? <div className="banner banner--error" role="alert">{turn.error}</div> : null}
      {turn.pending ? <span className="thinking"><span className="spinner" /> {turn.step ? STEP_LABELS[turn.step] ?? turn.step : "One moment…"}</span> : null}
      {turn.draft ? <div className="msg__bubble talk__draft"><small>Draft answer · checking citations</small><div>{turn.draft}</div></div> : null}
      <ReplyParts parts={turn.parts} onSay={(text) => onTell(text)} onAsk={(text) => onTell(text, true)} onSettled={(at, parts) => settle(turn.id, at, parts)} />
    </div>
  );
}
