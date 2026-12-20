import { useState } from "react";
import type { GlossaryEntry } from "../api/types";

export function Explain({ entry, compact }: { entry?: GlossaryEntry; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!entry) return null;
  return (
    <details
      className={compact ? "explain explain--compact" : "explain"}
      open={open}
      onToggle={(event) => setOpen((event.currentTarget as HTMLDetailsElement).open)}
    >
      <summary aria-label={`What ${entry.label} means`}>
        {compact ? "?" : "What does this mean?"}
      </summary>
      <div className="explain__body">
        <p>{entry.means}</p>
        <p>
          <strong>What to do if it moves.</strong> {entry.impact}
        </p>
        <p className="explain__caveat">
          <strong>What it does not mean.</strong> {entry.does_not_mean}
        </p>
      </div>
    </details>
  );
}

export function ObjectiveBanner({
  objective,
  baselineSubstituted,
}: {
  objective?: {
    label: string;
    objective_id: string;
    summary: string;
    trades_away: string;
    weights: Record<string, number>;
  };
  baselineSubstituted?: string;
}) {
  if (!objective) return null;
  const composite = Object.keys(objective.weights).length > 1;
  return (
    <div className="objective">
      <div className="objective__head">
        <span className="objective__label">Tuning for</span>
        <strong>{objective.label}</strong>
        <code className="muted small">{objective.objective_id}</code>
      </div>
      <p className="muted small">{objective.summary}</p>
      <p className="objective__trade small">
        <strong>Trades away:</strong> {objective.trades_away}
      </p>
      {composite ? (
        <p className="muted small">
          Weighted:{" "}
          {Object.entries(objective.weights)
            .map(([metric, weight]) => `${weight.toFixed(2)} x ${metric}`)
            .join(" + ")}
        </p>
      ) : null}
      {baselineSubstituted ? (
        <p className="muted small">Current configuration scores {baselineSubstituted}</p>
      ) : null}
    </div>
  );
}

export function MechanismTable({
  mechanisms,
  objectiveLabel,
}: {
  mechanisms?: Record<
    string,
    {
      objective_score: number | null;
      evaluated_queries: number;
      hybrid_gain?: number;
      provider?: string;
      semantic?: boolean;
    }
  >;
  objectiveLabel: string;
}) {
  if (!mechanisms || !Object.keys(mechanisms).length) return null;
  const hybrid = mechanisms.hybrid;
  const arms = Object.entries(mechanisms).filter(([name]) => name !== "hybrid");
  const beating = arms.filter(([, m]) => (m.hybrid_gain ?? 0) < 0);
  const stubbed = mechanisms.vector && mechanisms.vector.semantic === false;
  return (
    <div className="mechanisms">
      <table className="data-table">
        <thead>
          <tr>
            <th>Mechanism</th>
            <th>{objectiveLabel}</th>
            <th>What the merge adds</th>
          </tr>
        </thead>
        <tbody>
          {arms.map(([name, m]) => (
            <tr key={name}>
              <td>
                <code>{name}</code> arm alone
                {name === "vector" && m.provider ? (
                  <span className="muted small"> · {m.provider}</span>
                ) : null}
              </td>
              <td>{m.objective_score === null ? "—" : m.objective_score.toFixed(4)}</td>
              <td className={(m.hybrid_gain ?? 0) < 0 ? "mechanisms__loss" : undefined}>
                {m.hybrid_gain === undefined
                  ? "—"
                  : `${m.hybrid_gain >= 0 ? "+" : ""}${m.hybrid_gain.toFixed(4)}`}
              </td>
            </tr>
          ))}
          {hybrid ? (
            <tr className="mechanisms__hybrid">
              <td>
                <strong>hybrid</strong> (what is served)
              </td>
              <td>
                {hybrid.objective_score === null ? "—" : hybrid.objective_score.toFixed(4)}
              </td>
              <td className="muted">over {hybrid.evaluated_queries} queries</td>
            </tr>
          ) : null}
        </tbody>
      </table>
      {stubbed ? (
        <p className="tune-warning">
          {mechanisms.vector?.provider === "off" ? (
            <>
              No embedder is configured, so the vector arm found nothing and its row is
              an empty result rather than a semantic one. Set{" "}
              <code>search.embeddings.enabled</code> to measure it.
            </>
          ) : (
            <>
              The vector arm ran on the <code>stub</code> embedder — a deterministic
              bag-of-words hasher that exists so the offline suite can exercise the
              vector path without a network call. It behaves like a second lexical
              retriever, so its score says nothing about semantic retrieval. Configure a
              real <code>search.embeddings.provider</code> before reading that row as
              one.
            </>
          )}
        </p>
      ) : null}
      {beating.length ? (
        <p className="tune-warning">
          On this cohort the {beating.map(([n]) => n).join(" and ")} arm
          {beating.length > 1 ? "s" : ""} alone score
          {beating.length > 1 ? "" : "s"} <em>above</em> the merge. Hybrid retrieval is
          costing latency without earning it here — worth checking the arm weights, or
          whether the other arms have a usable index at all.
        </p>
      ) : (
        <p className="muted small">
          Measured by re-fusing the captured candidates with the other arms weighted to
          zero, so this costs no extra retrieval. Reported, never acted on automatically:
          dropping an arm has consequences beyond one cohort.
        </p>
      )}
    </div>
  );
}
