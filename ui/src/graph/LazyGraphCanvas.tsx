import { lazy, Suspense, type ComponentProps } from "react";
import type { GraphCanvas as EagerGraphCanvas } from "./GraphCanvas";

const Canvas = lazy(() => import("./GraphCanvas").then((module) => ({ default: module.GraphCanvas })));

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
