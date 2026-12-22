import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button } from "../components/form";
import type {
  CSSProperties,
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
  PointerEvent as ReactPointerEvent,
  ReactNode,
  RefObject,
} from "react";
import { canvasFitAvailableSize, mobileDockMaxHeight } from "./builderCanvasGeometry";
import { FIT_FLOOR, FIT_MARGIN, fitZoom, type Rect } from "./builderLayout";
import "./builderViewport.css";

const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2.5;
const FIT_GUTTER = FIT_MARGIN * 2;
const PAN_STEP = 64;

export interface BuilderViewportProps {
  tabIndex: number;
  "data-panning": boolean;
  onPointerDown: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onPointerMove: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onPointerUp: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onPointerCancel: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onLostPointerCapture: (event: ReactPointerEvent<HTMLDivElement>) => void;
  onClickCapture: (event: ReactMouseEvent<HTMLDivElement>) => void;
  onKeyDown: (event: ReactKeyboardEvent<HTMLDivElement>) => void;
}

export interface BuilderViewport {
  viewportRef: RefObject<HTMLDivElement>;
  worldRef: RefObject<HTMLDivElement>;
  toolbar: ReactNode;
  viewportProps: BuilderViewportProps;
  worldStyle: CSSProperties;
  fit: () => void;
  fitRect: (rect: Rect, zoom?: number) => void;
  available: () => { width: number; height: number };
  reset: () => void;
  scale: number;
  zoom: (delta: number) => void;
}

type Pan = {
  pointerId: number;
  button: number;
  x: number;
  y: number;
  left: number;
  top: number;
  moved: boolean;
};

function isInteractive(target: EventTarget | null) {
  return target instanceof Element &&
    Boolean(target.closest(".builder-card, .builder-port, .builder-target, button, input, select, textarea, a, summary, [data-builder-no-pan]"));
}

export function useBuilderViewport(): BuilderViewport {
  const viewportRef = useRef<HTMLDivElement>(null);
  const worldRef = useRef<HTMLDivElement>(null);
  const panRef = useRef<Pan | null>(null);
  const suppressClick = useRef(false);
  const spaceHeld = useRef(false);
  const [scale, setScale] = useState(1);
  const scaleRef = useRef(scale);
  const [panning, setPanning] = useState(false);

  const notifyLinks = useCallback(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    viewport.dispatchEvent(new Event("scroll"));
  }, []);

  const applyZoom = useCallback((requested: number, preserveCenter = true) => {
    const viewport = viewportRef.current;
    const previous = scaleRef.current;
    const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, requested));
    if (next === previous) return;
    const centerX = viewport ? (viewport.scrollLeft + viewport.clientWidth / 2) / previous : 0;
    const centerY = viewport ? (viewport.scrollTop + viewport.clientHeight / 2) / previous : 0;
    scaleRef.current = next;
    setScale(next);
    requestAnimationFrame(() => {
      const current = viewportRef.current;
      if (current && preserveCenter) {
        current.scrollLeft = Math.max(0, centerX * next - current.clientWidth / 2);
        current.scrollTop = Math.max(0, centerY * next - current.clientHeight / 2);
      }
      notifyLinks();
    });
  }, [notifyLinks]);

  const zoom = useCallback((delta: number) => {
    const factor = 1 + delta;
    if (Number.isFinite(factor) && factor > 0) applyZoom(scaleRef.current * factor);
  }, [applyZoom]);

  const reset = useCallback(() => {
    scaleRef.current = 1;
    setScale(1);
    requestAnimationFrame(() => {
      const viewport = viewportRef.current;
      if (viewport) {
        viewport.scrollLeft = 0;
        viewport.scrollTop = 0;
      }
      notifyLinks();
    });
  }, [notifyLinks]);

  const fit = useCallback(() => {
    const viewport = viewportRef.current;
    const world = worldRef.current;
    if (!viewport || !world) return;
    const bounds = world.getBoundingClientRect();
    const previous = scaleRef.current;
    const items = Array.from(world.querySelectorAll<HTMLElement>(".builder-card, .builder-target"));
    const boxes = items.map(item => item.getBoundingClientRect());
    const left = boxes.length ? Math.min(...boxes.map(box => box.left)) : bounds.left;
    const top = boxes.length ? Math.min(...boxes.map(box => box.top)) : bounds.top;
    const right = boxes.length ? Math.max(...boxes.map(box => box.right)) : bounds.right;
    const bottom = boxes.length ? Math.max(...boxes.map(box => box.bottom)) : bounds.bottom;
    const originX = (left - bounds.left) / previous;
    const originY = (top - bounds.top) / previous;
    const width = Math.max(1, (right - left) / previous);
    const height = Math.max(1, (bottom - top) / previous);
    const viewportRect = viewport.getBoundingClientRect();
    const dock = viewport.closest(".builder-surface")?.querySelector<HTMLElement>(".builder-dock");
    const available = canvasFitAvailableSize({
      left: viewportRect.left,
      top: viewportRect.top,
      right: viewportRect.right,
      bottom: viewportRect.bottom,
      width: viewport.clientWidth,
      height: viewport.clientHeight,
    }, dock?.getBoundingClientRect(), 0);
    const next = Math.max(FIT_FLOOR, fitZoom({ x: 0, y: 0, width, height }, available));
    scaleRef.current = next;
    setScale(next);
    requestAnimationFrame(() => {
      const current = viewportRef.current;
      if (current) {
        current.scrollLeft = Math.max(0, originX * next - FIT_GUTTER / 2);
        current.scrollTop = Math.max(0, originY * next - FIT_GUTTER / 2);
      }
      notifyLinks();
    });
  }, [notifyLinks]);

  const available = useCallback(() => {
    const viewport = viewportRef.current;
    if (!viewport) return { width: 1, height: 1 };
    const viewportRect = viewport.getBoundingClientRect();
    const dock = viewport.closest(".builder-surface")?.querySelector<HTMLElement>(".builder-dock");
    const room = canvasFitAvailableSize({
      left: viewportRect.left, top: viewportRect.top, right: viewportRect.right, bottom: viewportRect.bottom,
      width: viewport.clientWidth, height: viewport.clientHeight,
    }, dock?.getBoundingClientRect(), 0);
    return room;
  }, []);

  const fitRect = useCallback((rect: Rect, requested?: number) => {
    const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, requested ?? Math.max(FIT_FLOOR, fitZoom(rect, available()))));
    scaleRef.current = next;
    setScale(next);
    requestAnimationFrame(() => {
      const current = viewportRef.current;
      if (current) {
        current.scrollLeft = Math.max(0, rect.x * next - FIT_MARGIN);
        current.scrollTop = Math.max(0, rect.y * next - FIT_MARGIN);
      }
      notifyLinks();
    });
  }, [available, notifyLinks]);

  const onPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch") return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest(".builder-port")) return;
    const node = target?.closest(".builder-node");
    const isMiddlePan = event.button === 1;
    const isSpacePan = event.button === 0 && spaceHeld.current;
    const isBackgroundPan = event.button === 0 && !spaceHeld.current;
    if (isBackgroundPan && isInteractive(event.target)) return;
    if ((isMiddlePan || isSpacePan) && isInteractive(event.target) && !node) return;
    if (!isMiddlePan && !isSpacePan && !isBackgroundPan) return;
    suppressClick.current = false;
    const viewport = event.currentTarget;
    event.preventDefault();
    viewport.setPointerCapture(event.pointerId);
    panRef.current = {
      pointerId: event.pointerId,
      button: event.button,
      x: event.clientX,
      y: event.clientY,
      left: viewport.scrollLeft,
      top: viewport.scrollTop,
      moved: false,
    };
    setPanning(true);
  }, []);

  const onPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panRef.current;
    if (!pan || pan.pointerId !== event.pointerId) return;
    const dx = event.clientX - pan.x;
    const dy = event.clientY - pan.y;
    if (!pan.moved && Math.hypot(dx, dy) > 3) pan.moved = true;
    event.currentTarget.scrollLeft = pan.left - dx;
    event.currentTarget.scrollTop = pan.top - dy;
  }, []);

  const finishPan = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panRef.current;
    if (!pan || pan.pointerId !== event.pointerId) return;
    panRef.current = null;
    if (pan.moved && pan.button === 0) suppressClick.current = true;
    setPanning(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    notifyLinks();
  }, [notifyLinks]);

  const onClickCapture = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
    if (!suppressClick.current) return;
    suppressClick.current = false;
    event.preventDefault();
    event.stopPropagation();
  }, []);

  const onKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.code === "Space") {
      spaceHeld.current = true;
      event.preventDefault();
      return;
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowRight" || event.key === "ArrowUp" || event.key === "ArrowDown") {
      const viewport = viewportRef.current;
      if (!viewport) return;
      event.preventDefault();
      if (event.key === "ArrowLeft") viewport.scrollLeft -= PAN_STEP;
      if (event.key === "ArrowRight") viewport.scrollLeft += PAN_STEP;
      if (event.key === "ArrowUp") viewport.scrollTop -= PAN_STEP;
      if (event.key === "ArrowDown") viewport.scrollTop += PAN_STEP;
      notifyLinks();
      return;
    }
    if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoom(0.1);
    } else if (event.key === "-") {
      event.preventDefault();
      zoom(-0.1);
    } else if (event.key === "0") {
      event.preventDefault();
      reset();
    } else if (event.key.toLowerCase() === "f") {
      event.preventDefault();
      fit();
    }
  }, [fit, notifyLinks, reset, zoom]);

  useEffect(() => {
    const releaseSpace = (event: KeyboardEvent) => {
      if (event.code === "Space") spaceHeld.current = false;
    };
    const releaseOnBlur = () => { spaceHeld.current = false; };
    window.addEventListener("keyup", releaseSpace);
    window.addEventListener("blur", releaseOnBlur);
    return () => {
      window.removeEventListener("keyup", releaseSpace);
      window.removeEventListener("blur", releaseOnBlur);
    };
  }, []);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const world = worldRef.current;
    if (!viewport || !world || typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(notifyLinks);
    });
    observer.observe(viewport);
    observer.observe(world);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [notifyLinks]);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const surface = viewport?.closest<HTMLElement>(".builder-surface");
    const dock = surface?.querySelector<HTMLElement>(".builder-dock");
    if (!viewport || !surface || !dock || typeof ResizeObserver === "undefined") return;

    let frame = 0;
    const updateDockLimit = () => {
      const viewportBounds = viewport.getBoundingClientRect();
      const dockBounds = dock.getBoundingClientRect();
      if (viewportBounds.width <= 0 || dockBounds.width < viewportBounds.width * 0.8) {
        dock.style.removeProperty("--builder-mobile-dock-max-height");
        return;
      }
      const surfaceBounds = surface.getBoundingClientRect();
      const bottomInset = Math.max(0, surfaceBounds.bottom - dockBounds.bottom);
      const maxHeight = mobileDockMaxHeight(surfaceBounds.bottom, viewportBounds.top, bottomInset);
      dock.style.setProperty("--builder-mobile-dock-max-height", `${maxHeight}px`);
    };
    const scheduleUpdate = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(updateDockLimit);
    };
    const observer = new ResizeObserver(scheduleUpdate);
    observer.observe(surface);
    observer.observe(viewport);
    for (const item of surface.querySelectorAll<HTMLElement>(".builder-tools, .builder-workspace-hint, .builder-ask, .builder-topbar")) {
      observer.observe(item);
    }
    updateDockLimit();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      dock.style.removeProperty("--builder-mobile-dock-max-height");
    };
  }, []);

  useLayoutEffect(() => {
    const frame = requestAnimationFrame(notifyLinks);
    return () => cancelAnimationFrame(frame);
  }, [scale, notifyLinks]);

  const viewportProps = useMemo<BuilderViewportProps>(() => ({
    tabIndex: 0,
    "data-panning": panning,
    onPointerDown,
    onPointerMove,
    onPointerUp: finishPan,
    onPointerCancel: finishPan,
    onLostPointerCapture: finishPan,
    onClickCapture,
    onKeyDown,
  }), [finishPan, onClickCapture, onKeyDown, onPointerDown, onPointerMove, panning]);

  const toolbar = (
    <div className="builder-viewport-toolbar builder-zoom-pill" role="group" aria-label="Catalog view controls">
      <Button variant="plain" onClick={fit} title="Fit the catalog to this view">Fit</Button>
      <Button variant="plain" onClick={() => zoom(-0.1)} aria-label="Zoom out" title="Zoom out">−</Button>
      <output aria-label={`Zoom ${Math.round(scale * 100)} percent`}>{Math.round(scale * 100)}%</output>
      <Button variant="plain" onClick={() => zoom(0.1)} aria-label="Zoom in" title="Zoom in">+</Button>
      <Button variant="plain" onClick={reset} title="Return to 100% and the top left">Reset</Button>
    </div>
  );

  return {
    viewportRef,
    worldRef,
    toolbar,
    viewportProps,
    worldStyle: { zoom: scale, transformOrigin: "top left" },
    fit,
    fitRect,
    available,
    reset,
    scale,
    zoom,
  };
}
