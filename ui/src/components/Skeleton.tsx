import "./skeleton.css";

export function SkeletonRows({ rows = 6, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, index) => (
        <div className="skeleton__row" key={index} aria-hidden="true">
          <span className="skeleton__bar skeleton__bar--dot" />
          <span className="skeleton__bar" style={{ width: `${34 + ((index * 17) % 40)}%` }} />
          <span className="skeleton__bar skeleton__bar--short" />
        </div>
      ))}
    </div>
  );
}

export function PageSkeleton({ rows }: { rows?: number }) {
  return (
    <div className="page page--wide">
      <div className="skeleton__title skeleton__bar" aria-hidden="true" />
      <SkeletonRows rows={rows} label="Loading page" />
    </div>
  );
}

export function GraphSkeleton() {
  return (
    <div className="skeleton-graph" role="status" aria-label="Loading the graph">
      <svg viewBox="0 0 400 260" aria-hidden="true">
        <path d="M200 130L90 70M200 130L320 80M200 130L120 210M200 130L300 200M90 70L60 140" />
        {[[200, 130, 18], [90, 70, 11], [320, 80, 12], [120, 210, 10], [300, 200, 13], [60, 140, 8]].map(([cx, cy, r]) => (
          <circle key={`${cx}-${cy}`} cx={cx} cy={cy} r={r} />
        ))}
      </svg>
      <span className="muted small">Loading the graph…</span>
    </div>
  );
}
