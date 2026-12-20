import { GRAPH_LAYOUTS, MAX_DEPTH, MIN_DEPTH } from "../state/session";
import type { GraphLayout } from "../state/session";
import type { HorizonMode } from "./useHorizonGraph";
import { Button, Select } from "../components/form";

interface HorizonControlsProps {
  mode: HorizonMode;
  depth: number;
  centerLabel: string | null;
  surfacedCount: number;
  nodeCount: number;
  truncated: boolean;
  busy: boolean;
  dirty: boolean;
  layout: GraphLayout;
  onLayout: (layout: GraphLayout) => void;
  onDepth: (depth: number) => void;
  onShowAll: (value: boolean) => void;
  onClearAnswerFilter: () => void;
  onClear: () => void;
}

export function HorizonControls({
  mode,
  depth,
  layout,
  onLayout,
  centerLabel,
  surfacedCount,
  nodeCount,
  truncated,
  busy,
  dirty,
  onDepth,
  onShowAll,
  onClearAnswerFilter,
  onClear,
}: HorizonControlsProps) {
  const bounded = mode !== "all";
  return (
    <div className="horizon">
      <div className="horizon__row">
        <span className="graph-badge">{nodeCount} nodes</span>
        {truncated ? (
          <span
            className="graph-badge graph-badge--warning"
            title="This view reached its graph safety limit. Recenter the node or use Show all to inspect the wider graph."
          >
            limited view
          </span>
        ) : null}
        {busy ? <span className="graph-badge">loading…</span> : null}
        {mode === "answer" ? (
          <Button variant="plain"
            className="graph-badge graph-badge--action"
            onClick={onClearAnswerFilter}
            title="Stop filtering to the last answer and go back to the full horizon"
          >
            {surfacedCount} from answer ✕
          </Button>
        ) : null}
        {dirty ? (
          <Button variant="plain"
            className="graph-badge graph-badge--action"
            onClick={onClear}
            title="Clear the selected node, the answer filter and the center — back to the plain view"
          >
            Clear ✕
          </Button>
        ) : null}
      </div>

      <div className="horizon__row">
        {bounded ? (
          <>
            <span className="horizon__label">Depth</span>
            <Button variant="icon" size="small"
              onClick={() => onDepth(depth - 1)}
              disabled={depth <= MIN_DEPTH || busy}
              aria-label="Show one layer less"
              title="One layer less"
            >
              −
            </Button>
            <span className="horizon__value" aria-live="polite">
              {depth}
            </span>
            <Button variant="icon" size="small"
              onClick={() => onDepth(depth + 1)}
              disabled={depth >= MAX_DEPTH || busy}
              aria-label="Show one layer more"
              title="One layer more"
            >
              +
            </Button>
            <Button size="small" onClick={() => onShowAll(true)} disabled={busy}>
              Show all
            </Button>
          </>
        ) : (
          <>
            <span className="horizon__label">Whole graph</span>
            <Button size="small" onClick={() => onShowAll(false)} disabled={busy}>
              Back to {depth} layers
            </Button>
          </>
        )}
        <Select plain
          className="btn btn--small"
          value={layout}
          onChange={(event) => onLayout(event.target.value as GraphLayout)}
          disabled={busy}
          title="How the canvas arranges nodes"
          aria-label="Graph layout"
        >
          {GRAPH_LAYOUTS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>
      </div>

      {bounded && centerLabel ? (
        <div className="horizon__row horizon__row--center" title={centerLabel}>
          <span className="horizon__label">Around</span>
          <span className="horizon__center">{centerLabel}</span>
        </div>
      ) : null}
    </div>
  );
}
