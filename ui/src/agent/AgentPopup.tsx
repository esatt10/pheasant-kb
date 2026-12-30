import { Suspense, lazy, useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged } from "../api/client";
import { tabOf, touchedCss } from "./pageModel";
import { popup, usePageState } from "./pageStore";
import "./popup.css";

const AgentPanel = lazy(() => import("./AgentPanel").then((module) => ({ default: module.AgentPanel })));

export function AgentPopup() {
  const { pathname } = useLocation();
  const { popup: open, touched } = usePageState();
  const tab = tabOf(pathname);
  const before = useRef(tab);
  useEffect(() => {
    if (before.current !== tab) popup.moved();
    before.current = tab;
  }, [tab]);
  useEffect(() => {
    let base = getActiveKnowledgeBase();
    return onKnowledgeBaseChanged(() => {
      if (getActiveKnowledgeBase() !== base) popup.moved();
      base = getActiveKnowledgeBase();
    });
  }, []);
  return (
    <>
      {touched.length ? <style>{`${touchedCss(touched)} { background: var(--accent-soft); box-shadow: inset 3px 0 0 var(--accent); }`}</style> : null}
      {open && tab ? <Suspense fallback={null}><AgentPanel key="agent" tab={tab} /></Suspense> : null}
    </>
  );
}
