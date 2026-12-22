import { useEffect, type RefObject } from "react";

export function keyboardInset(bottom: number, viewport: { offsetTop: number; height: number } | null | undefined): number {
  if (!viewport) return 0;
  const covered = Math.round(bottom - (viewport.offsetTop + viewport.height));
  return covered > 0 ? covered : 0;
}

export function useKeyboardInset(ref: RefObject<HTMLElement>, enabled: boolean) {
  useEffect(() => {
    const element = ref.current;
    const viewport = window.visualViewport;
    if (!element || !viewport || !enabled) return;
    const place = () => {
      const zoomed = viewport.scale > 1.01;
      const inset = zoomed ? 0 : keyboardInset(element.getBoundingClientRect().bottom, viewport);
      element.style.setProperty("--keyboard-inset", `${inset}px`);
    };
    place();
    viewport.addEventListener("resize", place);
    viewport.addEventListener("scroll", place);
    return () => {
      viewport.removeEventListener("resize", place);
      viewport.removeEventListener("scroll", place);
      element.style.removeProperty("--keyboard-inset");
    };
  }, [ref, enabled]);
}
