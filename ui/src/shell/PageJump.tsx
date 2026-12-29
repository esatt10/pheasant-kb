import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Button } from "../components/form";
import { FloatingButton, FloatingCluster } from "./Floating";
import { MOST, current, isLong, named, place } from "./pageJumpModel";
import "./pageJump.css";

const SETTLE_MS = 200;
const MARKS = ["[data-jump]", "h2", "h3"];

const ACROSS = [0.5, 0.3, 0.7, 0.12];

function scrollerIn(main: HTMLElement): HTMLElement | null {
  for (const share of ACROSS) {
    const found = scrollerAt(main, share);
    if (found && isLong(found)) return found;
  }
  return null;
}

function scrollerAt(main: HTMLElement, share: number): HTMLElement | null {
  const box = main.getBoundingClientRect();
  let at = document.elementFromPoint(box.left + box.width * share, box.top + box.height / 2);
  let found: HTMLElement | null = null;
  while (at && at !== main) {
    if (at instanceof HTMLElement && at.scrollHeight > at.clientHeight + 1) {
      const flow = getComputedStyle(at).overflowY;
      const fills = at.clientHeight >= main.clientHeight * 0.5;
      if ((flow === "auto" || flow === "scroll") && fills) found = at;
    }
    at = at.parentElement;
  }
  return at === main ? found : null;
}

function marksIn(scroller: HTMLElement): HTMLElement[] {
  for (const selector of MARKS) {
    const seen = [...scroller.querySelectorAll<HTMLElement>(selector)].filter(
      (one) => one.offsetParent !== null && named(one.dataset.jump || one.textContent),
    );
    if (seen.length > 1) return seen;
  }
  return [];
}

const topOf = (mark: HTMLElement, scroller: HTMLElement) =>
  mark.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;

export function PageJump() {
  const { pathname, search } = useLocation();
  const scroller = useRef<HTMLElement | null>(null);
  const cluster = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const [spot, setSpot] = useState<{ x: number; y: number } | null>(null);
  const [away, setAway] = useState(false);
  const [open, setOpen] = useState(false);
  const [marks, setMarks] = useState<HTMLElement[]>([]);
  const [here, setHere] = useState(-1);

  const look = useCallback(() => {
    const main = document.getElementById("main");
    const found = main && scrollerIn(main);
    if (!main || !found) {
      scroller.current = null;
      setSpot(null);
      setOpen(false);
      return;
    }
    scroller.current = found;
    const at = place(
      found.getBoundingClientRect(),
      main.getBoundingClientRect(),
      found.classList.contains("page"),
    );
    setSpot((was) => (was && was.x === at.x && was.y === at.y ? was : at));
    setAway(found.scrollTop > found.clientHeight / 2);
  }, []);

  useEffect(() => {
    const main = document.getElementById("main");
    if (!main) return;
    let timer = 0;
    const later = () => {
      if (!timer)
        timer = window.setTimeout(() => {
          timer = 0;
          look();
        }, SETTLE_MS);
    };
    const changes = new MutationObserver(later);
    changes.observe(main, { childList: true, subtree: true });
    const sizes = new ResizeObserver(later);
    sizes.observe(main);
    main.addEventListener("scroll", later, { capture: true, passive: true });
    later();
    return () => {
      window.clearTimeout(timer);
      changes.disconnect();
      sizes.disconnect();
      main.removeEventListener("scroll", later, { capture: true });
    };
  }, [look]);
  useEffect(() => setOpen(false), [pathname, search]);

  const close = useCallback(() => {
    setOpen(false);
    opener.current?.focus();
  }, []);
  useEffect(() => {
    if (!open) return;
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    const press = (event: PointerEvent) => {
      if (!cluster.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("keydown", key);
    window.addEventListener("pointerdown", press);
    return () => {
      window.removeEventListener("keydown", key);
      window.removeEventListener("pointerdown", press);
    };
  }, [open, close]);

  if (!spot) return null;

  const show = () => {
    const box = scroller.current;
    if (!box) return;
    const found = marksIn(box).slice(-MOST);
    setMarks(found);
    setHere(current(found.map((one) => topOf(one, box)), box.scrollTop + 24));
    setOpen(true);
  };
  const go = (top: number, mark?: HTMLElement) => {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    scroller.current?.scrollTo({ top, behavior: calm ? "auto" : "smooth" });
    setOpen(false);
    const target = mark ?? scroller.current;
    if (!target) return;
    if (!target.hasAttribute("tabindex")) target.tabIndex = -1;
    target.focus({ preventScroll: true });
  };

  return (
    <div ref={cluster} className="pagejump" style={{ left: spot.x, top: spot.y }}>
      {open ? (
        <nav className="pagejump__panel" aria-label="On this page">
          <Button variant="plain" className="pagejump__item" onClick={() => go(0)}>
            Top of page
          </Button>
          <ul className="pagejump__list">
            {marks.map((mark, at) => (
              <li key={at}>
                <Button
                  variant="plain"
                  className="pagejump__item"
                  aria-current={at === here ? "location" : undefined}
                  onClick={() => go(topOf(mark, scroller.current!) - 12, mark)}
                >
                  {named(mark.dataset.jump || mark.textContent)}
                </Button>
              </li>
            ))}
          </ul>
          <Button
            variant="plain"
            className="pagejump__item"
            onClick={() => go(scroller.current?.scrollHeight ?? 0)}
          >
            End of page
          </Button>
        </nav>
      ) : null}
      <FloatingCluster label="Move around this page" direction="column">
        {away ? <FloatingButton icon="up" label="Back to top" onClick={() => go(0)} /> : null}
        <FloatingButton
          ref={opener}
          icon="contents"
          label="On this page"
          aria-expanded={open}
          active={open}
          onClick={() => (open ? close() : show())}
        />
      </FloatingCluster>
    </div>
  );
}
