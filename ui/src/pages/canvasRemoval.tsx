import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, MouseEvent as ReactMouseEvent } from "react";

/**
 * Reversible, canvas-local hiding for nodes. This never changes the underlying
 * catalog, linked files, or groups; callers only omit hidden nodes at render.
 * A stationary 550ms pointer hold delegates to the caller. Moving 10px,
 * releasing, leaving the element, or cancelling before the hold expires cancels it.
 */
export function useCanvasRemoval<T>(onHold: (node: T, x: number, y: number) => void) {
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(() => new Set());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const start = useRef<{ pointerId: number; x: number; y: number; node: T } | null>(null);
  const suppressClick = useRef(false);

  const clear = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    start.current = null;
  }, []);

  useEffect(() => clear, [clear]);

  const hide = useCallback((id: string) => {
    setHiddenIds(previous => {
      if (previous.has(id)) return previous;
      const next = new Set(previous);
      next.add(id);
      return next;
    });
  }, []);

  const restore = useCallback((id?: string) => {
    setHiddenIds(previous => {
      if (!previous.size) return previous;
      if (id === undefined) return new Set();
      if (!previous.has(id)) return previous;
      const next = new Set(previous);
      next.delete(id);
      return next;
    });
  }, []);

  const onPointerDown = useCallback((event: ReactPointerEvent, node: T) => {
    // Mouse right-click is handled by contextmenu; only primary mouse/touch/pen
    // can start a hold gesture.
    if ((event.pointerType === "mouse" && event.button !== 0) || event.button > 0) return;
    clear();
    suppressClick.current = false;
    start.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, node };
    const pending = start.current;
    timer.current = setTimeout(() => {
      if (start.current === pending) {
        clear();
        suppressClick.current = true;
        onHold(node, pending.x, pending.y);
      }
    }, 550);
  }, [clear, onHold]);

  const onPointerMove = useCallback((event: ReactPointerEvent) => {
    const pending = start.current;
    if (!pending || pending.pointerId !== event.pointerId) return;
    if (Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > 10) clear();
  }, [clear]);

  const onPointerEnd = useCallback((event: ReactPointerEvent) => {
    if (start.current?.pointerId === event.pointerId) clear();
  }, [clear]);

  const onClickCapture = useCallback((event: ReactMouseEvent) => {
    if (!suppressClick.current) return;
    suppressClick.current = false;
    event.preventDefault();
    event.stopPropagation();
  }, []);

  return {
    hiddenIds, setHiddenIds,
    hide,
    restore,
    restoreAll: () => restore(),
    removalHandlers: (node: T) => ({
      onPointerDown: (event: ReactPointerEvent) => onPointerDown(event, node),
      onPointerMove,
      onPointerUp: onPointerEnd,
      onPointerCancel: onPointerEnd,
      onPointerLeave: onPointerEnd,
      onLostPointerCapture: onPointerEnd,
      onClickCapture,
    }),
  };
}
