import { useLayoutEffect, useRef } from "react";
import { useLocation, useNavigationType } from "react-router-dom";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged } from "../api/client";

/** Restore the initiating control only on history traversal. The scrolling
 * element is the page inside the shell, outside browser scroll restoration. */
export function useSyncReturn() {
  const { key, pathname } = useLocation();
  const action = useNavigationType();
  const visits = useRef(new Map<string, { source: string; top: number }>());
  useLayoutEffect(() => onKnowledgeBaseChanged(() => visits.current.clear()), []);
  useLayoutEffect(() => {
    if (pathname !== "/sources" && pathname !== "/syncs") return;
    const main = document.getElementById("main");
    if (!main) return;
    const history = visits.current;
    const id = JSON.stringify([getActiveKnowledgeBase(), key]);
    const remember = (event: MouseEvent) => {
      const origin = event.target instanceof Element
        ? event.target.closest<HTMLElement>("[data-sync-origin]") : null;
      const source = origin?.dataset.syncOrigin;
      if (!source) return;
      history.set(id, { source, top: origin.closest(".page")?.scrollTop ?? 0 });
      if (history.size > 30) history.delete(history.keys().next().value!);
    };
    main.addEventListener("click", remember, true);
    const saved = action === "POP" && history.get(id);
    let observer: MutationObserver | undefined;
    let timeout: number | undefined;
    if (saved) {
      const restore = () => {
        if (document.activeElement !== document.body && !main.contains(document.activeElement)) return true;
        const origin = main.querySelector<HTMLElement>(
          '[data-sync-origin="' + CSS.escape(saved.source) + '"]:not(:disabled)',
        );
        if (!origin) return false;
        const page = origin.closest(".page");
        if (page) page.scrollTop = saved.top;
        origin.focus({ preventScroll: true });
        origin.scrollIntoView({ block: "nearest", inline: "nearest" });
        return true;
      };
      // A cache miss or lazy route can mount the row after this effect.
      if (!restore()) {
        observer = new MutationObserver(() => {
          if (document.activeElement !== document.body || restore()) observer?.disconnect();
        });
        observer.observe(main, { childList: true, subtree: true });
        timeout = window.setTimeout(() => observer?.disconnect(), 5000);
      }
    }
    return () => {
      main.removeEventListener("click", remember, true);
      observer?.disconnect();
      window.clearTimeout(timeout);
    };
  }, [action, key, pathname]);
}
