import { memo, useMemo, type MouseEvent, type PointerEvent, type RefObject } from "react";
import { Button } from "../components/form";
import { QuestionChip } from "./BuilderQuestions";
import { selectionExpression, type LiveSelector, type Member } from "./builderTree";
import { CARD_HEIGHT, CARD_WIDTH } from "./builderLayout";

export type CardNode = { id: string; name: string; description?: string; kb: string; kind: string; files: Member[]; file?: Member; selector?: LiveSelector };

type Handlers = {
  onPointerDown: (event: PointerEvent) => void; onPointerMove: (event: PointerEvent) => void; onPointerUp: (event: PointerEvent) => void;
  onPointerCancel: (event: PointerEvent) => void; onPointerLeave: (event: PointerEvent) => void; onLostPointerCapture: (event: PointerEvent) => void;
  onClickCapture: (event: MouseEvent) => void;
};

export type CardApi = {
  hold: (node: CardNode) => Handlers;
  register: (element: HTMLDivElement, node: CardNode) => void;
  nodeDown: (event: PointerEvent<HTMLButtonElement>, node: CardNode) => void;
  nodeMove: (event: PointerEvent<HTMLButtonElement>) => void;
  nodeUp: (event: PointerEvent<HTMLButtonElement>) => void;
  nodeCancel: () => void;
  nodeClickCapture: (event: MouseEvent<HTMLButtonElement>) => void;
  click: (id: string) => void;
  portDown: (event: PointerEvent<HTMLButtonElement>, node: CardNode, all: boolean) => void;
  portMove: (event: PointerEvent<HTMLButtonElement>) => void;
  portCancel: () => void;
  portUp: (event: PointerEvent<HTMLButtonElement>) => void;
  portClick: (event: MouseEvent<HTMLButtonElement>, node: CardNode, all: boolean) => void;
  question: (node: CardNode) => void;
  showHidden: () => void;
};

export type CardProps = {
  node: CardNode; api: RefObject<CardApi>; left: number; top: number; expanded: boolean; count?: number; hidden: number;
  focused: boolean; selected: number; ready: boolean; loading: boolean; mutable: boolean;
};

const plural = (n: number) => n.toLocaleString() + (n === 1 ? " file" : " files");

export function Glyph({ kind }: { kind: string }) {
  return <svg className="builder-glyph" aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
    {kind === "file" ? <path d="M6 3h8l5 5v13H6z M14 3v6h5 M9 13h7 M9 17h5" /> :
      kind === "kb" ? <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v14a8 3 0 0 0 16 0V5 M4 12a8 3 0 0 0 16 0" /></> :
      kind === "topic" ? <><path d="M12 7v5M6 17v-5h12v5"/><circle cx="12" cy="5" r="2.5"/><circle cx="6" cy="19" r="2.5"/><circle cx="18" cy="19" r="2.5"/></> :
      <path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10H3z M3 10h18"/>}
  </svg>;
}

function Card({ node, api, left, top, expanded, count, hidden, focused, selected, ready, loading, mutable }: CardProps) {
  const all = !!selected && selected === node.files.length && ready;
  const linked = selected > 0 && (!expanded || !!node.file);
  const label = node.file ? node.file.path : node.name;
  const hold = api.current!.hold(node);
  const scope = useMemo(() => ({ expression: node.selector ? selectionExpression([], [{ include: true, selector: node.selector }]) : selectionExpression(node.files) }),
    [node.id, node.files.length]);
  return <div className={`builder-card${focused ? " focused" : ""}${selected ? " allocated" : ""}`}
    ref={el => { if (el) api.current!.register(el, node); }} data-card-id={node.id}
    style={{ left, top, width: CARD_WIDTH, height: CARD_HEIGHT }} data-linked={linked} data-kind={node.kind}>
    <Button variant="plain" className="builder-node" {...hold}
      onPointerDown={e => { hold.onPointerDown(e); api.current!.nodeDown(e, node); }}
      onPointerMove={e => { hold.onPointerMove(e); api.current!.nodeMove(e); }}
      onPointerUp={e => { hold.onPointerUp(e); api.current!.nodeUp(e); }}
      onPointerCancel={e => { hold.onPointerCancel(e); api.current!.nodeCancel(); }}
      onClickCapture={e => { hold.onClickCapture(e); api.current!.nodeClickCapture(e); }}
      onClick={() => api.current!.click(node.id)} title={node.description || label}
      aria-expanded={node.file ? undefined : expanded} aria-pressed={node.file ? focused : undefined}>
      <Glyph kind={node.kind} />
      <span><strong>{node.name}</strong><small>{loading ? "Loading…" :
        node.file ? (node.file.size == null ? "Preview file" : Math.max(1, Math.round(node.file.size / 1024)) + " KB · Preview") :
        plural(count ?? node.files.length)}{selected > 0 && " · " + selected + " linked"}</small></span>
      {!node.file && <span className="builder-chevron">{expanded ? "⌄" : "›"}</span>}
    </Button>
    {hidden > 0 && <Button variant="plain" className="builder-collapsed" title="Show the collapsed level" aria-label={hidden + " collapsed items. Show them"}
      onClick={() => api.current!.showHidden()}>+{hidden.toLocaleString()}</Button>}
    {node.files.length > 0 && ready && <Button variant="plain" className="builder-port" disabled={!mutable}
      aria-label={(all ? "Unlink " : "Connect ") + label} title={all ? "Remove from draft" : "Click to connect or drag to the new KB"}
      onPointerDown={e => api.current!.portDown(e, node, all)} onPointerMove={e => api.current!.portMove(e)}
      onPointerCancel={() => api.current!.portCancel()} onPointerUp={e => api.current!.portUp(e)}
      onClick={e => api.current!.portClick(e, node, all)}>{all ? "✓" : "+"}</Button>}
    {node.files.length > 0 && <QuestionChip className="builder-node-question" scope={scope} open={() => api.current!.question(node)} />}
  </div>;
}

const same = (a: CardProps, b: CardProps) =>
  a.node.id === b.node.id && a.node.name === b.node.name && a.node.description === b.node.description && a.node.kind === b.node.kind &&
  a.node.files.length === b.node.files.length && a.node.file?.size === b.node.file?.size && a.node.file?.path === b.node.file?.path &&
  a.left === b.left && a.top === b.top && a.expanded === b.expanded && a.count === b.count && a.hidden === b.hidden &&
  a.focused === b.focused && a.selected === b.selected && a.ready === b.ready && a.loading === b.loading && a.mutable === b.mutable && a.api === b.api;

export const BuilderCard = memo(Card, same);
