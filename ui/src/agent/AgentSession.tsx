import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { ModelDialog } from "../chat/ModelDialog";
import { KeywordReference, insertKeyword, useKeywordReference } from "../chat/KeywordReference";
import { settingsLabel } from "../chat/trustModel";
import { Button } from "../components/form";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { useSessionId } from "../hooks/useSessionId";
import { FloatingButton } from "../shell/Floating";
import { ModelControl, SessionPanel } from "../session/SessionPanel";
import { SaveThread } from "../session/SaveThread";
import { ONLY_IN_ASK, listOf, requestOf, textOf, valueOf, webOf } from "../session/settingsModel";
import { useSessionSettings } from "../session/useSessionSettings";
import type { ChatTurn } from "../state/session";
import { agent, useAgent } from "./workspaceStore";

export function AgentSession({ id, turns, corner = null }: { id: string; turns: ChatTurn[]; corner?: HTMLElement | null }) {
  const compact = useMediaQuery("(max-width: 860px)");
  const { draft, routing } = useAgent();
  const settings = useSessionSettings(id, "agent", "");
  const { held } = settings;
  const [open, setOpen] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [sessionId, setSessionId] = useSessionId();
  const status = useQuery({ queryKey: ["assistant-status", sessionId], queryFn: () => api.assistantStatus(sessionId) });
  const reference = useKeywordReference();
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => agent.carry(requestOf(held), sessionId), [held, sessionId]);
  const shared = {
    settings,
    routing: routing ?? null,
    onRouting: agent.route,
    status: status.data,
    onConnectModel: () => setConnecting(true),
  };
  const chip = settingsLabel({
    depth: valueOf(held, "length"),
    sources: listOf(held, "sources"),
    path: textOf(held, "path_prefix") || null,
    web: webOf(held),
    asOf: textOf(held, "as_of") || null,
  });
  const keywords = status.data?.keywords ?? [];
  const cornered = compact && corner !== null;
  const page = useMemo(() => ({ current: corner?.closest<HTMLElement>(".chat") ?? null }), [corner]);
  const changed = Boolean(held?.changed.length || routing);
  return (
    <div className={cornered ? "agentpage__settings agentpage__settings--corner" : "agentpage__settings"} ref={row}>
      {cornered ? createPortal(
        <FloatingButton
          icon="sliders"
          label={changed ? "Answer settings, changed" : "Answer settings"}
          className={changed ? "chat__changed" : undefined}
          aria-expanded={open}
          aria-haspopup="dialog"
          onClick={() => setOpen(true)}
        />,
        corner,
      ) : null}
      <SessionPanel
        {...shared}
        place="agent"
        open={open}
        onOpen={setOpen}
        compact={compact}
        chip={cornered ? null : held?.changed.length ? `${chip} · changed` : chip}
        top={keywords.length ? <Button size="small" aria-pressed={reference.open} onClick={reference.toggle}>@ keywords</Button> : null}
      >
        <SaveThread id={id} turns={turns} />
        <details className="answer-settings__union">
          <summary>Only in Ask</summary>
          <dl className="session-only">{Object.entries(ONLY_IN_ASK).map(([what, why]) => <div key={what}><dt>{what}</dt><dd>{why}</dd></div>)}</dl>
        </details>
      </SessionPanel>
      {compact ? null : <ModelControl {...shared} />}
      <KeywordReference
        keywords={keywords}
        draft={draft}
        pinned={reference.open}
        anchorRef={cornered ? page : row}
        onClose={() => reference.setOpen(false)}
        onInsert={(text) => agent.draft(insertKeyword(draft, text))}
      />
      {connecting ? (
        <ModelDialog
          status={status.data}
          sessionId={sessionId}
          onSession={(next) => {
            setSessionId(next);
            void status.refetch();
          }}
          onClose={() => setConnecting(false)}
        />
      ) : null}
    </div>
  );
}
