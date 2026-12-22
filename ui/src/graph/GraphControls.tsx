import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { GraphNode } from "../api/types";
import { Button, TextInput } from "../components/form";
import { FloatingButton, FloatingCluster } from "../shell/Floating";
import { GRAPH_LAYOUTS, MAX_DEPTH, MIN_DEPTH, type GraphLayout } from "../state/session";
import { GraphLegend } from "./GraphLegend";
import type { HorizonMode } from "./useHorizonGraph";

export type GraphPopover = "search" | "layout" | "filter" | null;

interface GraphControlsProps {
  mode: HorizonMode;
  depth: number;
  centerLabel: string | null;
  surfacedCount: number;
  nodes: GraphNode[];
  loading: boolean;
  refreshing: boolean;
  truncated: boolean;
  dirty: boolean;
  layout: GraphLayout;
  counts: Record<string, number>;
  hiddenTypes: string[];
  panelOpen: boolean;
  sheetOpen: boolean;
  popover: GraphPopover;
  onPopover: (next: GraphPopover) => void;
  onBack?: () => void;
  onLayout: (layout: GraphLayout) => void;
  onDepth: (depth: number) => void;
  onShowAll: (value: boolean) => void;
  onToggleType: (type: string) => void;
  onClearAnswerFilter: () => void;
  onClear: () => void;
  onFit: () => void;
  onZoom: (factor: number) => void;
  onPanel: () => void;
  onFind: (nodeId: string) => void;
}

export function GraphControls(props: GraphControlsProps) {
  const { mode, depth, nodes, loading, popover, onPopover } = props;
  const bounded = mode !== "all";
  const toggle = (next: Exclude<GraphPopover, null>) => onPopover(popover === next ? null : next);
  const where = bounded ? props.centerLabel ?? "this knowledge base" : "Whole graph";
  const count = loading ? "loading…" : `${nodes.length.toLocaleString()} nodes${props.truncated ? " · limited" : ""}`;
  return (
    <>
      <div className={`graph-status${popover ? " graph-status--behind" : ""}`}>
        {props.onBack ? <FloatingButton icon="back" label="Back to Ask" onClick={props.onBack} /> : null}
        <div
          className="graph-status__chip"
          role="status"
          title={props.truncated ? `${where}. This view reached its safety limit; centre a node or show the whole graph.` : where}
        >
          {props.refreshing || loading ? <span className="spinner" aria-hidden="true" /> : null}
          <b>{where}</b>
          <span>{count}</span>
        </div>
        {mode === "answer" ? (
          <FloatingButton icon="ask" label={`Showing ${props.surfacedCount} from the last answer. Show everything around it`} active onClick={props.onClearAnswerFilter} />
        ) : null}
        {props.dirty ? <FloatingButton icon="close" label="Clear the selection, centre and filters" onClick={props.onClear} /> : null}
      </div>

      <FloatingCluster label="Find and arrange" place="top-right" direction="column">
        <FloatingButton icon="search" label="Find a node" active={popover === "search"} aria-expanded={popover === "search"} onClick={() => toggle("search")} />
        <FloatingButton icon="layout" label="Layout" active={popover === "layout"} aria-expanded={popover === "layout"} onClick={() => toggle("layout")} />
        <FloatingButton icon="filter" label="Legend and node types" active={popover === "filter"} aria-expanded={popover === "filter"} onClick={() => toggle("filter")} />
      </FloatingCluster>

      {popover ? (
        <Popover label={popover === "search" ? "Find a node" : popover === "layout" ? "Layout" : "Legend and node types"} onClose={() => onPopover(null)}>
          {popover === "search" ? (
            <FindNode nodes={nodes} onFind={(id) => { onPopover(null); props.onFind(id); }} />
          ) : popover === "layout" ? (
            <div className="graph-choices" role="radiogroup" aria-label="Layout">
              {GRAPH_LAYOUTS.map((option) => (
                <Button
                  variant="plain"
                  key={option.value}
                  role="radio"
                  aria-checked={props.layout === option.value}
                  className="graph-choice"
                  onClick={() => { props.onLayout(option.value); onPopover(null); }}
                >
                  {option.label}
                </Button>
              ))}
            </div>
          ) : (
            <GraphLegend counts={props.counts} hidden={props.hiddenTypes} onToggle={props.onToggleType} />
          )}
        </Popover>
      ) : null}

      {props.sheetOpen ? null : (
        <>
          <div className="graph-depth">
            {bounded ? (
              <FloatingCluster label="Depth" joined>
                <FloatingButton icon="minus" label="One layer less" disabled={depth <= MIN_DEPTH || loading} onClick={() => props.onDepth(depth - 1)} />
                <span className="graph-depth__value" aria-live="polite" title={`${depth} layers around the centre`}>{depth}</span>
                <FloatingButton icon="plus" label="One layer more" disabled={depth >= MAX_DEPTH || loading} onClick={() => props.onDepth(depth + 1)} />
              </FloatingCluster>
            ) : null}
            <FloatingButton
              icon="layers"
              label={bounded ? "Show the whole graph" : `Back to ${depth} layers`}
              active={!bounded}
              aria-pressed={!bounded}
              disabled={loading}
              onClick={() => props.onShowAll(bounded)}
            />
          </div>
          <FloatingCluster label="View" place="bottom-right" direction="column">
            <FloatingButton icon="plus" label="Zoom in" className="graph-zoom-step" onClick={() => props.onZoom(1.3)} />
            <FloatingButton icon="minus" label="Zoom out" className="graph-zoom-step" onClick={() => props.onZoom(1 / 1.3)} />
            <FloatingButton icon="fit" label="Fit to view" onClick={props.onFit} />
            <FloatingButton icon="panel" label="Diagnostics, path and node" active={props.panelOpen} aria-expanded={props.panelOpen} onClick={props.onPanel} />
          </FloatingCluster>
        </>
      )}
    </>
  );
}

function Popover({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  return (
    <div
      className="graph-popover"
      role="dialog"
      aria-label={label}
      onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); onClose(); } }}
    >
      {children}
    </div>
  );
}

function FindNode({ nodes, onFind }: { nodes: GraphNode[]; onFind: (nodeId: string) => void }) {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState("");
  const term = text.trim().toLowerCase();
  const near = term
    ? nodes.filter((node) => (node.label ?? node.id).toLowerCase().includes(term)).slice(0, 8)
    : [];
  const elsewhere = useQuery({
    queryKey: ["graph-find", asked],
    queryFn: () => api.search(asked, "graph", 8),
    enabled: asked.length > 1,
    retry: false,
  });
  const shown = new Set(near.map((node) => node.id));
  const far = (asked === text.trim() ? elsewhere.data?.results ?? [] : [])
    .filter((hit) => hit.node_id && !shown.has(hit.node_id));
  return (
    <form className="graph-find" role="search" onSubmit={(event) => { event.preventDefault(); setAsked(text.trim()); }}>
      <TextInput autoFocus value={text} onChange={(event) => setText(event.target.value)} aria-label="Node name" placeholder="Node name" />
      <Button size="small" type="submit" disabled={term.length < 2} pending={elsewhere.isFetching}>Search all</Button>
      <ul className="graph-find__results">
        {near.map((node) => <Found key={node.id} label={node.label ?? node.id} note={node.type} onPick={() => onFind(node.id)} />)}
        {far.map((hit) => <Found key={hit.node_id!} label={hit.title ?? hit.relative_path ?? hit.node_id!} note={hit.source_id ?? undefined} onPick={() => onFind(hit.node_id!)} />)}
      </ul>
      {elsewhere.error ? <p className="error small">{(elsewhere.error as Error).message}</p> : null}
      {term && !near.length && !far.length && !elsewhere.isFetching ? (
        <p className="muted small">{asked === text.trim() ? "Nothing matches." : "Not in this view. Search all looks in the whole graph."}</p>
      ) : null}
    </form>
  );
}

function Found({ label, note, onPick }: { label: string; note?: string; onPick: () => void }) {
  return (
    <li>
      <Button variant="plain" className="graph-choice" onClick={onPick}>
        <span className="graph-find__label">{label}</span>
        {note ? <span className="muted">{note.replace(/_/g, " ")}</span> : null}
      </Button>
    </li>
  );
}
