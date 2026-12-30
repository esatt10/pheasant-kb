import { useEffect, useLayoutEffect, useRef, type KeyboardEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { MicButton, useDictation } from "../chat/MicButton";
import { dictationUnsupported, spliceAtCaret } from "../chat/dictation";
import { Button, TextArea } from "../components/form";
import { useSessionId } from "../hooks/useSessionId";
import { agent, useAgent } from "./workspaceStore";

const TALLEST = 160;

export function AgentComposer({ busy, placeholder = "Ask, or say what to change", onSay = agent.say }: {
  busy: boolean;
  placeholder?: string;
  onSay?: (text: string) => void;
}) {
  const { draft } = useAgent();
  const box = useRef<HTMLTextAreaElement>(null);
  const caret = useRef<number | null>(null);
  const held = useRef(draft);
  held.current = draft;
  const [sessionId] = useSessionId();
  const voice = useQuery({ queryKey: ["assistant-voice", sessionId], queryFn: () => api.voiceStatus(sessionId), staleTime: 60_000 });
  const dictation = useDictation({
    sessionId,
    maxSeconds: voice.data?.max_seconds ?? 60,
    onLive: () => box.current?.focus(),
    onText: (text, separate) => {
      const value = held.current;
      const start = caret.current ?? box.current?.selectionStart ?? value.length;
      const next = spliceAtCaret(value, start, caret.current ?? box.current?.selectionEnd ?? value.length, text, separate);
      held.current = next.value;
      caret.current = next.caret;
      agent.draft(next.value);
    },
  });
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    if (caret.current !== null) element.setSelectionRange(caret.current, caret.current);
    caret.current = null;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, TALLEST)}px`;
  }, [draft]);
  useEffect(() => {
    if (window.matchMedia("(pointer: fine)").matches) box.current?.focus();
  }, []);
  const send = () => {
    if (!draft.trim() || busy) return;
    dictation.cancel();
    onSay(draft);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    send();
  };
  return (
    <div className="chat__composer">
      <div className="composer">
        <TextArea plain ref={box} rows={1} value={draft} aria-label="Tell the agent" placeholder={placeholder} onChange={(event) => agent.draft(event.target.value)} onKeyDown={onKeyDown} />
        {voice.data?.available ? <MicButton control={dictation} unavailable={dictation.state === "off" ? dictationUnsupported() : null} /> : null}
        {busy ? (
          <Button variant="plain" className="composer__send composer__stop" onClick={agent.stop} aria-label="Stop" title="Stop">■</Button>
        ) : (
          <Button variant="plain" className="composer__send" onClick={send} disabled={!draft.trim()} aria-label="Send" title="Send (Enter)">↑</Button>
        )}
      </div>
      {dictation.notice ? <p className="composer__hint" role="status">{dictation.notice}</p> : null}
    </div>
  );
}
