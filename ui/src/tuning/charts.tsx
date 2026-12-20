import { useId, useState } from "react";
import { Explain } from "./explain";
import type { GlossaryEntry, TuningHistogram, TuningSweepPoint } from "../api/types";

const AXIS = "var(--border-strong)";
const GRID = "var(--graph-grid)";
const INK = "var(--muted)";

function niceExtent(values: number[]): [number, number] {
  const finite = values.filter((v) => Number.isFinite(v));
  if (!finite.length) return [0, 1];
  let low = Math.min(...finite);
  let high = Math.max(...finite);
  if (low === high) {
    const pad = Math.abs(low) * 0.1 || 0.5;
    low -= pad;
    high += pad;
  }
  return [low, high];
}

export interface SweepChartProps {
  parameter: string;
  stage: string;
  metric: string;
  points: TuningSweepPoint[];
  baseline?: number | null;
}

export function SweepChart({ parameter, stage, metric, points, baseline }: SweepChartProps) {
  const [hover, setHover] = useState<number | null>(null);
  const clipId = useId();
  const usable: { trial_id: string; value: number; metric: number; cost_class: string }[] =
    points.flatMap((p) =>
      typeof p.value === "number" && typeof p.metric === "number"
        ? [
            {
              trial_id: p.trial_id,
              value: p.value,
              metric: p.metric,
              cost_class: p.cost_class,
            },
          ]
        : [],
    );
  if (usable.length < 2) return null;

  const width = 320;
  const height = 150;
  const pad = { top: 14, right: 32, bottom: 28, left: 42 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const [xLow, xHigh] = niceExtent(usable.map((p) => p.value));
  const [yLow, yHigh] = niceExtent([
    ...usable.map((p) => p.metric),
    ...(typeof baseline === "number" ? [baseline] : []),
  ]);
  const x = (v: number) => pad.left + ((v - xLow) / (xHigh - xLow || 1)) * plotW;
  const y = (v: number) => pad.top + plotH - ((v - yLow) / (yHigh - yLow || 1)) * plotH;

  const path = usable.map((p, i) => `${i ? "L" : "M"}${x(p.value)},${y(p.metric)}`).join(" ");
  const best = usable.reduce((a, b) => (b.metric > a.metric ? b : a));
  const active = hover === null ? null : usable[hover];

  return (
    <figure className="sweep">
      <figcaption>
        <strong>{parameter}</strong>
        <span className="muted small"> · {stage}</span>
      </figcaption>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${metric} as ${parameter} varies`}
      >
        <defs>
          <clipPath id={clipId}>
            <rect x={pad.left} y={pad.top} width={plotW} height={plotH} />
          </clipPath>
        </defs>
        {[0, 0.5, 1].map((t) => (
          <line
            key={t}
            x1={pad.left}
            x2={pad.left + plotW}
            y1={pad.top + plotH * t}
            y2={pad.top + plotH * t}
            stroke={GRID}
            strokeWidth={1}
          />
        ))}
        <line
          x1={pad.left}
          x2={pad.left}
          y1={pad.top}
          y2={pad.top + plotH}
          stroke={AXIS}
          strokeWidth={1}
        />
        {typeof baseline === "number" && baseline >= yLow && baseline <= yHigh ? (
          <>
            <line
              x1={pad.left}
              x2={pad.left + plotW}
              y1={y(baseline)}
              y2={y(baseline)}
              stroke={AXIS}
              strokeWidth={1}
              strokeDasharray="4 3"
            />
            <text
              x={width - 3}
              y={y(baseline) + 3}
              fill={INK}
              fontSize={9}
              textAnchor="end"
            >
              now
            </text>
          </>
        ) : null}
        <path
          d={path}
          fill="none"
          stroke="var(--accent)"
          strokeWidth={2}
          clipPath={`url(#${clipId})`}
        />
        {usable.map((p, i) => (
          <g key={p.trial_id || i}>
            <circle
              cx={x(p.value)}
              cy={y(p.metric)}
              r={p === best ? 5 : 4}
              fill={p === best ? "var(--accent)" : "var(--bg-raised)"}
              stroke="var(--accent)"
              strokeWidth={2}
            />
            <circle
              cx={x(p.value)}
              cy={y(p.metric)}
              r={11}
              fill="transparent"
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
            />
          </g>
        ))}
        <text x={pad.left} y={height - 8} fill={INK} fontSize={9}>
          {xLow.toPrecision(3)}
        </text>
        <text x={pad.left + plotW} y={height - 8} fill={INK} fontSize={9} textAnchor="end">
          {xHigh.toPrecision(3)}
        </text>
        <text x={pad.left - 6} y={pad.top + 4} fill={INK} fontSize={9} textAnchor="end">
          {yHigh.toFixed(2)}
        </text>
        <text x={pad.left - 6} y={pad.top + plotH} fill={INK} fontSize={9} textAnchor="end">
          {yLow.toFixed(2)}
        </text>
      </svg>
      <div className="sweep__readout">
        {active ? (
          <span>
            <code>
              {parameter} = {active.value}
            </code>{" "}
            → {active.metric.toFixed(4)}
            <span className="muted small"> ({active.cost_class})</span>
          </span>
        ) : (
          <span className="muted small">
            best {best.value} → {best.metric.toFixed(4)} · hover a point
          </span>
        )}
      </div>
    </figure>
  );
}

export function StageBars({
  histogram,
  actionable,
  help,
  explain,
}: {
  histogram: TuningHistogram;
  actionable: Set<string>;
  help: Record<string, string>;
  explain?: (term: string) => GlossaryEntry | undefined;
}) {
  const ranked = histogram.ranked ?? [];
  const worst = Math.max(1, ...ranked.map((e) => e.count));
  if (!ranked.length) {
    return (
      <p className="muted">
        Every evidenced query returned its known positive. There is nothing to attribute.
      </p>
    );
  }
  return (
    <ul className="stages">
      {ranked.map((entry) => {
        const reachable = actionable.has(entry.stage);
        return (
          <li key={entry.stage} className={reachable ? "stage" : "stage stage--unreachable"}>
            <div className="stage__head">
              <strong>{entry.stage}</strong>
              <span className="muted small">
                {entry.count} · {reachable ? "tunable" : "not reachable by any parameter"}
              </span>
            </div>
            <div className="stage__bar">
              <div
                className="stage__fill"
                style={{ width: `${Math.round((entry.count / worst) * 100)}%` }}
                title={`${entry.count} of ${histogram.misses} misses`}
              />
            </div>
            <p className="muted small">{help[entry.stage] ?? ""}</p>
            <Explain entry={explain?.(entry.stage)} />
          </li>
        );
      })}
    </ul>
  );
}

export function RateTile({
  label,
  value,
  denominator,
  hint,
  tone = "neutral",
  entry,
}: {
  label: string;
  value: number | null;
  denominator: string;
  hint?: string;
  tone?: "neutral" | "good" | "bad";
  entry?: GlossaryEntry;
}) {
  return (
    <div className={`rate-tile rate-tile--${tone}`}>
      <div className="rate-tile__label">
        {label}
        <Explain entry={entry} compact />
      </div>
      <div className="rate-tile__value">
        {value === null ? <span className="muted">—</span> : `${(value * 100).toFixed(1)}%`}
      </div>
      <div className="rate-tile__denominator muted small">{denominator}</div>
      {hint ? <div className="rate-tile__hint muted small">{hint}</div> : null}
    </div>
  );
}
