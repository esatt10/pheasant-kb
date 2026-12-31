import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ApiError, inBase, request } from "../api/client";
import { useActiveKnowledgeBase } from "../api/activeKnowledgeBase";
import { useKeyboardInset } from "../chat/useKeyboardInset";
import { Button } from "../components/form";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { localZone } from "../schedules/model";
import { BottomSheet } from "../shell/BottomSheet";
import { AgentComposer } from "./AgentComposer";
import { AgentSession } from "./AgentSession";
import { Turns } from "./Turns";
import { Aim } from "./aim";
import { ASK, aboutSays, chipsOf, sentPage, showsBase, type Offer, type PageLooks } from "./pageModel";
import { PassagesFound } from "../chat/SpeedLedger";
import { useAhead } from "./ahead";
import { early } from "./earlyModel";
import { popup, popupIsOpen, usePageState } from "./pageStore";
import type { Reply } from "./talkModel";
import { agent, useAgent } from "./workspaceStore";
import "./agent.css";
import "./popup.css";

const HOLDS = ".modal, .cmdbar, .answer-settings--open, .menu";

export function AgentPanel({ tab }: { tab: string }) {
  const compact = useMediaQuery("(max-width: 860px)");
  const { id: session, turns, busy, draft } = useAgent();
  const { open, picked: ticked, selected, left } = usePageState();
  const picked = useMemo(() => [...selected, ...ticked], [selected, ticked]);
  const base = useActiveKnowledgeBase();
  const now = useMemo(
    () => ({ tab, knowledgeBase: showsBase(tab) ? base.id : "", open, picked, left }),
    [tab, base.id, open, picked, left],
  );
  const whole = useMemo(() => sentPage(now), [now]);
  const ahead = useAhead(draft, base.id, Boolean(busy));
  const looks = useQuery({
    queryKey: ["agent-page", whole],
    queryFn: async () => (await look(whole)).page,
    placeholderData: (before) => (before?.tab === tab ? before : undefined),
    staleTime: 15_000,
    retry: false,
  });
  const lost = looks.error instanceof ApiError && looks.error.code === "PAGE_ITEM_NOT_FOUND";
  const page = lost ? sentPage(now, false) : whole;
  const chips = chipsOf(page, looks.data, [...open, ...picked], base.entry?.name ?? "");
  const label = looks.data?.label ?? tab.charAt(0).toUpperCase() + tab.slice(1).replace(/-/g, " ");
  const about = aboutSays(label, chips);
  const aimed = useMemo(() => ({ scope: "workspace" as const, knowledgeBase: "", session }), [session]);
  const say = (text: string) => agent.say(text, { page }, about);
  const take = (offer: Offer) => {
    if (offer.begin !== undefined) {
      agent.draft(offer.begin);
      document.querySelector<HTMLTextAreaElement>(".agentpop textarea")?.focus();
    } else agent.say(offer.say ?? offer.label, { page, steps: offer.steps, set: offer.set }, about);
  };
  useEffect(() => agent.resume(), []);
  const body = (
    <Aim.Provider value={aimed}>
      <div className="agentpop__chips" role="group" aria-label="What the agent sees">
        {chips.map((chip) => (
          <span key={chip.key} className={`agentpop__chip${chip.picked ? " agentpop__chip--picked" : ""}`} title={chip.says || undefined}>
            <span className="agentpop__name">{chip.name}</span>
            <Button variant="plain" className="agentpop__drop" aria-label={`Leave out ${chip.name}`} onClick={() => popup.leaveOut(chip.key)}>×</Button>
          </span>
        ))}
        {chips.length ? null : <span className="muted small">Only the tab: {label}</span>}
      </div>
      {lost ? <p className="muted small agentpop__note">What is open here can’t be opened by the agent, so it sees only the knowledge base.</p> : null}
      <div className="agentpop__scroll"><Turns /></div>
      {looks.data?.offers.length && !busy ? (
        <div className="agentpop__offers" role="group" aria-label="You can press">
          {looks.data.offers.map((offer) => <Button key={offer.label} size="small" onClick={() => take(offer)}>{offer.label}</Button>)}
        </div>
      ) : null}
      <PassagesFound found={ahead} />
      <AgentComposer busy={Boolean(busy)} placeholder={chips.some((one) => one.key !== "knowledge_base") ? "Ask about this, or say what to do" : "Ask, or say what to do"} onSay={say} />
      <AgentSession id={session} turns={turns} />
    </Aim.Provider>
  );
  return createPortal(<Frame compact={compact} fresh={turns.length > 0} raised={tab === ASK}>{body}</Frame>, document.body);
}

async function look(page: ReturnType<typeof sentPage>): Promise<{ page: PageLooks | undefined }> {
  const reply = await inBase("", () =>
    request<Reply>("/agent/talk", { method: "POST", body: JSON.stringify({ text: "", scope: "workspace", tz: localZone(), answer: false, page }) }),
  );
  return { page: early.seen(reply).page };
}

function Frame({ compact, fresh, raised, children }: { compact: boolean; fresh: boolean; raised: boolean; children: ReactNode }) {
  const host = useRef<HTMLDivElement>(null);
  const [back] = useState(() => document.activeElement as HTMLElement | null);
  useKeyboardInset(host, compact);
  useEffect(() => {
    host.current?.querySelector<HTMLElement>("textarea")?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector(HOLDS)) popup.hide();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      if (popupIsOpen()) return;
      const to = back?.isConnected ? back : document.querySelector<HTMLElement>(".topbar__agent");
      to?.focus();
    };
  }, []);
  const head = (
    <div className="agentpop__head">
      <strong>Agent</strong>
      {fresh ? <Button variant="ghost" size="small" onClick={agent.clear}>New</Button> : null}
      <Link className="btn btn--ghost btn--small" to="/agent">Open in Agent</Link>
      {compact ? null : <Button variant="ghost" size="small" aria-label="Close the agent" onClick={popup.hide}>Done</Button>}
    </div>
  );
  return (
    <div ref={host} className={`agentpop agentpage${compact ? " agentpop--sheet" : raised ? " agentpop--raised" : ""}`}>
      {compact ? (
        <BottomSheet label="Agent" onClose={popup.hide} full={fresh}>{head}{children}</BottomSheet>
      ) : (
        <section className="agentpop__panel" role="dialog" aria-label="Agent">{head}{children}</section>
      )}
    </div>
  );
}
