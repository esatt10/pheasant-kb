import { lazy, Suspense, type ComponentProps } from "react";
import type { GraphCanvas as EagerGraphCanvas } from "./GraphCanvas";

const Canvas = lazy(() => import("./GraphCanvas").then((module) => ({ default: module.GraphCanvas })));

/**
 * The graph canvas, loaded the first time a graph is drawn. Cytoscape is the
 * largest library the app ships (most of what was a 450 kB first download),
 * and a person who opens the app to ask a question on a phone, or to check
 * Activity, never draws one.
 */
export function GraphCanvas(props: ComponentProps<typeof EagerGraphCanvas>) {
  return (
    <Suspense
      fallback={
        <div className="graph-canvas-loading centered muted small" role="status">
          <span className="spinner" /> Loading the graph…
        </div>
      }
    >
      <Canvas {...props} />
    </Suspense>
  );
}
