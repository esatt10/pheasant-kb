import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { Button } from "../components/form";
import {
  MODEL_CARD,
  NEW_MODEL,
  SOURCE_CARD,
  arrange,
  bounds,
  describePicks,
  fitView,
  linkPath,
  modelHeight,
  zoomAt,
  type Links,
  type Point,
  type View,
} from "./model";

export interface SourceCard {
  id: string;
  name: string;
  files: number | null;
  missing?: boolean;
}

export interface ModelCard {
  id: string;
  name: string;
  links: Links | null;
  counts: Record<string, number | null>;
  dirty: boolean;
}

export type Selection = { kind: "kb"; id: string } | { kind: "model"; id: string } | null;

const files = (n: number | null) => (n === null ? "counting files…" : `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`);

export function Canvas({
  sources,
  models,
  positions,
  selection,
  target,
  onMove,
  onArrange,
  onSelect,
  onOpen,
  onLink,
  onUnlink,
  onExplore,
}: {
  sources: SourceCard[];
  models: ModelCard[];
  positions: Record<string, Point>;
  selection: Selection;
  target: string;
  onMove: (key: string, at: Point) => void;
  onArrange: () => void;
  onSelect: (next: Selection) => void;
  onOpen: (next: Selection) => void;
  onLink: (kb: string, model: string) => void;
  onUnlink: (kb: string, model: string) => void;
  onExplore: (kb: string, model: string) => void;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>({ x: 48, y: 48, k: 1 });
  const [room, setRoom] = useState({ width: 0, height: 0 });
  const [link, setLink] = useState<{ kb: string; at: Point; over: string | null; armed: boolean } | null>(null);
  const gesture = useRef<
    | { kind: "pan"; pointer: number; x: number; y: number; from: View; moved: boolean }
    | { kind: "card"; pointer: number; key: string; x: number; y: number; from: Point; moved: boolean; pick: Selection }
    | { kind: "link"; pointer: number; x: number; y: number; moved: boolean }
    | null
  >(null);
  const touches = useRef(new Map<number, Point>());
  const auto = useRef(true);

  const kbsOf = (model: ModelCard) => Object.keys(model.links ?? {}).sort();
  const placed = useMemo(
    () => arrange(sources.map((kb) => kb.id), models.map((model) => ({ id: model.id, kbs: kbsOf(model) })), positions),
    [sources, models, positions],
  );
  const boxes = [
    ...sources.map((kb) => ({ ...placed[`kb:${kb.id}`], ...SOURCE_CARD })),
    ...models.map((model) => ({ ...placed[`model:${model.id}`], width: MODEL_CARD.width, height: modelHeight(kbsOf(model).length) })),
  ];
  const fit = () => {
    const el = frame.current;
    auto.current = true;
    if (el && boxes.length) setView(fitView(bounds(boxes), { width: el.clientWidth, height: el.clientHeight }));
  };

  useLayoutEffect(() => {
    const el = frame.current;
    if (!el) return;
    const read = () => setRoom({ width: el.clientWidth, height: el.clientHeight });
    read();
    const observer = new ResizeObserver(read);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const shape = `${sources.map((kb) => kb.id).join()}|${models.map((model) => model.id).join()}`;
  const fitted = useRef("");
  useLayoutEffect(() => {
    if (!room.width || !boxes.length || (fitted.current === shape && !auto.current)) return;
    fitted.current = shape;
    fit();
  }, [shape, room.width, room.height]);

  useEffect(() => {
    const el = frame.current;
    if (!el) return;
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      auto.current = false;
      const box = el.getBoundingClientRect();
      const step = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
      setView((held) => zoomAt(held, { x: event.clientX - box.left, y: event.clientY - box.top }, Math.exp(-step * (event.ctrlKey ? 0.01 : 0.0015))));
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);
  useEffect(() => {
    if (!link) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        gesture.current = null;
        setLink(null);
      }
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [link]);

  const local = (event: { clientX: number; clientY: number }): Point => {
    const box = frame.current!.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };
  const world = (event: { clientX: number; clientY: number }): Point => {
    const at = local(event);
    return { x: (at.x - view.x) / view.k, y: (at.y - view.y) / view.k };
  };
  const modelUnder = (event: { clientX: number; clientY: number }) =>
    document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>("[data-model]")?.dataset.model ?? null;
  const capture = (event: PointerEvent) => frame.current?.setPointerCapture(event.pointerId);

  const down = (event: PointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch") {
      touches.current.set(event.pointerId, local(event));
      if (touches.current.size === 2) {
        gesture.current = null;
        return;
      }
    }
    if (gesture.current) return;
    const element = event.target as HTMLElement;
    const onCard = element.closest("[data-card]");
    if (event.button === 2 || event.button === 1 || (event.pointerType === "touch" && !onCard)) {
      event.preventDefault();
      capture(event);
      gesture.current = { kind: "pan", pointer: event.pointerId, x: event.clientX, y: event.clientY, from: view, moved: false };
      return;
    }
    if (event.button === 0 && !onCard && !element.closest("button")) {
      if (link?.armed) setLink(null);
      else onSelect(null);
    }
  };
  const move = (event: PointerEvent<HTMLDivElement>) => {
    const held = touches.current;
    if (held.has(event.pointerId)) {
      const before = [...held.values()];
      held.set(event.pointerId, local(event));
      if (held.size === 2) {
        const after = [...held.values()];
        const span = (points: Point[]) => Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y) || 1;
        const middle = (points: Point[]) => ({ x: (points[0].x + points[1].x) / 2, y: (points[0].y + points[1].y) / 2 });
        const from = middle(before);
        const to = middle(after);
        setView((current) => zoomAt({ ...current, x: current.x + to.x - from.x, y: current.y + to.y - from.y }, to, span(after) / span(before)));
        return;
      }
    }
    if (link?.armed && !gesture.current) {
      setLink({ ...link, at: world(event), over: modelUnder(event) });
      return;
    }
    const now = gesture.current;
    if (!now || now.pointer !== event.pointerId) return;
    const dx = event.clientX - now.x;
    const dy = event.clientY - now.y;
    if (!now.moved && Math.hypot(dx, dy) < 4) return;
    now.moved = true;
    if (now.kind !== "link") auto.current = false;
    if (now.kind === "pan") setView({ ...now.from, x: now.from.x + dx, y: now.from.y + dy });
    else if (now.kind === "card") onMove(now.key, { x: Math.round(now.from.x + dx / view.k), y: Math.round(now.from.y + dy / view.k) });
    else setLink((current) => current && { ...current, at: world(event), over: modelUnder(event) });
  };
  const up = (event: PointerEvent<HTMLDivElement>) => {
    touches.current.delete(event.pointerId);
    const now = gesture.current;
    if (!now || now.pointer !== event.pointerId) return;
    gesture.current = null;
    if (now.kind === "card" && !now.moved) {
      if (link?.armed && now.pick?.kind === "model") {
        onLink(link.kb, now.pick.id);
        setLink(null);
      } else onSelect(now.pick);
    }
    if (now.kind === "link" && link) {
      const over = modelUnder(event);
      if (now.moved) {
        if (over) onLink(link.kb, over);
        setLink(null);
      } else setLink({ ...link, armed: true });
    }
  };
  const cancel = (event: PointerEvent<HTMLDivElement>) => {
    touches.current.delete(event.pointerId);
    if (gesture.current?.pointer === event.pointerId) {
      gesture.current = null;
      setLink((current) => (current?.armed ? current : null));
    }
  };
  const grab = (event: PointerEvent, key: string, pick: Selection) => {
    if (event.button !== 0 || (event.target as HTMLElement).closest("[data-act]")) return;
    capture(event);
    gesture.current = { kind: "card", pointer: event.pointerId, key, x: event.clientX, y: event.clientY, from: placed[key], moved: false, pick };
  };
  const startLink = (event: PointerEvent, kb: string) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    capture(event);
    gesture.current = { kind: "link", pointer: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
    setLink({ kb, at: port(kb), over: null, armed: false });
  };
  const port = (kb: string): Point => ({ x: placed[`kb:${kb}`].x + SOURCE_CARD.width, y: placed[`kb:${kb}`].y + SOURCE_CARD.height / 2 });

  const wires = models.flatMap((model) =>
    kbsOf(model).filter((kb) => placed[`kb:${kb}`]).map((kb, index) => ({
      key: `${kb}>${model.id}`,
      kb,
      model: model.id,
      d: linkPath(port(kb), {
        x: placed[`model:${model.id}`].x,
        y: placed[`model:${model.id}`].y + MODEL_CARD.head + MODEL_CARD.row * (index + 0.5),
      }),
      active: (selection?.kind === "kb" && selection.id === kb) || (selection?.kind === "model" && selection.id === model.id),
    })),
  );
  const zoom = (factor: number) => {
    auto.current = false;
    setView((held) => zoomAt(held, { x: room.width / 2, y: room.height / 2 }, factor));
  };

  return (
    <div
      className={`kb-canvas${link ? " kb-canvas--linking" : ""}`}
      ref={frame}
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={up}
      onPointerCancel={cancel}
      onContextMenu={(event) => event.preventDefault()}
      aria-label="Knowledge base canvas"
      style={{ backgroundPosition: `${view.x}px ${view.y}px`, backgroundSize: `${24 * view.k}px ${24 * view.k}px` }}
    >
      <div className="kb-canvas__world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}>
        <svg className="kb-canvas__wires" aria-hidden="true">
          {wires.map((wire) => (
            <g key={wire.key} data-wire={wire.key} className={wire.active ? "is-active" : undefined} onClick={() => onExplore(wire.kb, wire.model)}>
              <path className="kb-wire__hit" d={wire.d} />
              <path className="kb-wire" d={wire.d} />
            </g>
          ))}
          {link ? <path className="kb-wire kb-wire--drawing" d={linkPath(port(link.kb), link.at)} /> : null}
        </svg>
        {sources.map((kb) => {
          const at = placed[`kb:${kb.id}`];
          const on = selection?.kind === "kb" && selection.id === kb.id;
          return (
            <div
              key={kb.id}
              data-card=""
              data-kb={kb.id}
              className={`kb-card${on ? " is-selected" : ""}${kb.missing ? " is-missing" : ""}`}
              style={{ left: at.x, top: at.y, width: SOURCE_CARD.width, height: SOURCE_CARD.height }}
              onPointerDown={(event) => grab(event, `kb:${kb.id}`, { kind: "kb", id: kb.id })}
              onDoubleClick={() => onOpen({ kind: "kb", id: kb.id })}
            >
              <Button variant="plain" className="kb-card__body" aria-pressed={on} onClick={(event) => { if (!event.detail) onSelect({ kind: "kb", id: kb.id }); }}>
                <strong>{kb.name}</strong>
                <small>{kb.missing ? "not available to you" : files(kb.files)}</small>
              </Button>
              {kb.missing ? null : (
                <Button
                  variant="plain"
                  data-act=""
                  className="kb-card__port"
                  aria-label={`Connect ${kb.name}`}
                  title="Drag to a new or existing knowledge base"
                  onPointerDown={(event) => startLink(event, kb.id)}
                  onClick={(event) => { if (!event.detail) onLink(kb.id, target); }}
                />
              )}
            </div>
          );
        })}
        {models.map((model) => {
          const at = placed[`model:${model.id}`];
          const on = selection?.kind === "model" && selection.id === model.id;
          const kbs = kbsOf(model);
          const known = kbs.map((kb) => model.counts[kb]);
          const total = known.some((n) => n === null || n === undefined) ? null : known.reduce<number>((n, more) => n + (more ?? 0), 0);
          const fresh = model.id === NEW_MODEL;
          return (
            <div
              key={model.id}
              data-card=""
              data-model={model.id}
              className={`kb-card kb-card--model${fresh ? " kb-card--new" : ""}${on ? " is-selected" : ""}${link?.over === model.id ? " is-over" : ""}`}
              style={{ left: at.x, top: at.y, width: MODEL_CARD.width, height: modelHeight(kbs.length) }}
              onPointerDown={(event) => grab(event, `model:${model.id}`, { kind: "model", id: model.id })}
              onDoubleClick={() => onOpen({ kind: "model", id: model.id })}
            >
              <Button variant="plain" className="kb-card__body kb-card__head" style={{ height: MODEL_CARD.head }} aria-pressed={on} onClick={(event) => { if (!event.detail) onSelect({ kind: "model", id: model.id }); }}>
                <strong>{model.name}</strong>
                <small>{fresh ? "New knowledge base" : model.dirty ? "Unsaved changes" : "Built knowledge base"}</small>
              </Button>
              {kbs.map((kb) => (
                <div className="kb-card__row" key={kb} style={{ height: MODEL_CARD.row }}>
                  <Button variant="plain" data-act="" className="kb-card__field" title={`Choose files from ${kb}`} onClick={() => onExplore(kb, model.id)}>
                    <span>{sources.find((entry) => entry.id === kb)?.name ?? kb}</span>
                    <small>{describePicks(model.links![kb])}</small>
                  </Button>
                  <Button variant="plain" data-act="" className="kb-card__drop" aria-label={`Disconnect ${kb} from ${model.name}`} title="Disconnect" onClick={() => onUnlink(kb, model.id)}>
                    ×
                  </Button>
                </div>
              ))}
              {kbs.length ? null : (
                <p className="kb-card__empty" style={{ height: MODEL_CARD.row }}>
                  {model.links === null ? "Built from selections this view can't draw" : "Drag a line here from a knowledge base"}
                </p>
              )}
              <p className="kb-card__foot" style={{ height: MODEL_CARD.foot }}>{kbs.length ? files(total) : ""}</p>
            </div>
          );
        })}
      </div>
      {link?.armed ? <p className="kb-canvas__hint" role="status">Click the knowledge base to connect to, or press Escape.</p> : null}
      <div className="kb-canvas__tools" role="group" aria-label="Canvas view">
        <Button variant="plain" aria-label="Zoom out" onClick={() => zoom(1 / 1.2)}>−</Button>
        <output aria-label="Zoom">{Math.round(view.k * 100)}%</output>
        <Button variant="plain" aria-label="Zoom in" onClick={() => zoom(1.2)}>+</Button>
        <Button variant="plain" onClick={fit}>Fit</Button>
        <Button variant="plain" onClick={() => { onArrange(); fitted.current = ""; }}>Arrange</Button>
      </div>
    </div>
  );
}
