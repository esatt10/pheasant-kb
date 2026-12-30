import { useMemo, useState } from "react";
import { Button } from "../components/form";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import {
  GateRow,
  HealthTile,
  MetricDetail,
  Sparkline,
} from "../evaluation/primitives";
import type { EvaluationMetricResult, EvaluationStatus } from "../api/types";
import { useOpenItem } from "../agent/OpenItem";
import { PreviewNotice } from "../components/PreviewNotice";
import { WikiMeasures } from "../wiki/WikiMeasures";

const TREND_METRICS = [
  "known_positive_reciprocal_rank",
  "known_positive_recall_at_5",
  "negative_exposure_at_5",
  "query_evidence_coverage",
];

const PHASES = [
  "snapshot",
  "cohorts",
  "proof",
  "variants",
  "replay",
  "metrics",
  "gates",
  "report",
  "persisting",
];

const TERMINAL = new Set(["completed", "truncated", "invalid", "failed", "interrupted"]);

const VECTOR_ORDER = [
  "evidence_coverage",
  "known_positive_retrieval_at_5",
  "known_positive_reciprocal_rank",
  "known_negative_exposure_at_5",
  "memory_attributable_gain",
  "future_query_generalization",
  "generalization_gap",
  "control_regression",
];

function orderedVector(vector: Record<string, unknown>): string[] {
  const known = VECTOR_ORDER.filter((name) => name in vector);
  const rest = Object.keys(vector).filter((name) => !VECTOR_ORDER.includes(name));
  return [...known, ...rest];
}

export function EvaluationPage() {
  const queryClient = useQueryClient();
  const [openMetric, setOpenMetric] = useState<string | null>(null);
  const [trendMetric, setTrendMetric] = useState(TREND_METRICS[0]);

  const status = useQuery({
    queryKey: ["evaluation", "status"],
    queryFn: () => api.evaluationStatus(),
    refetchInterval: (query) =>
      query.state.data?.status === "running" ? 1500 : query.state.data?.state === "queued" ? 5000 : false,
    retry: false,
  });

  const report = useQuery({
    queryKey: ["evaluation", "report", status.data?.run_id],
    queryFn: () => api.evaluationReport(),
    retry: false,
    enabled: status.data !== undefined && status.data.status !== "none",
  });

  const cohorts = useQuery({
    queryKey: ["evaluation", "cohorts"],
    queryFn: () => api.evaluationCohorts(),
    retry: false,
  });

  const trend = useQuery({
    queryKey: ["evaluation", "trend", trendMetric],
    queryFn: () => api.evaluationTrend({ metric: trendMetric, cohort: "anchor", variant: "B5" }),
    retry: false,
  });

  const start = useMutation({
    mutationFn: () => api.evaluationRun({ force: true }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["evaluation"] });
    },
  });

  const live = status.data;
  useOpenItem("measurement", live?.status === "none" ? null : live?.run_id);
  const finished = live && TERMINAL.has(live.status);
  const removeRun = useMutation({
    mutationFn: () => api.deleteEvaluationRun(live!.run_id!),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["evaluation"] }),
  });
  const data = report.data;

  const openMetricId = openMetric ? data?.health_vector?.[openMetric]?.metric_id : undefined;

  const detail = useQuery({
    queryKey: ["evaluation", "metric", openMetricId],
    queryFn: () => api.evaluationMetrics({ metric: openMetricId }),
    enabled: Boolean(openMetricId),
    retry: false,
  });

  const openCalculation = useMemo<EvaluationMetricResult | null>(() => {
    const rows = (detail.data?.results ?? []).filter((row) => row.query_id === null && row.result);
    const preferred = rows.find((row) => row.cohort_purpose === "anchor") ?? rows[0];
    return (preferred?.result as EvaluationMetricResult | undefined) ?? null;
  }, [detail.data]);

  if (status.isLoading) {
    return <div className="page"><p className="muted">Loading…</p></div>;
  }

  if (live && live.enabled === false && !finished && !report.data) {
    return (
      <div className="page eval-page">
        <header className="page__header">
          <h1>Retrieval quality</h1>
        </header>
        <WikiMeasures />
        <PreviewNotice feature="Retrieval quality" />
        <QualityState status={live} onRun={() => start.mutate()} running={start.isPending} />
        <section className="section eval-section">
          <p className="muted small">
            A batch replays the questions people asked in this knowledge base against a
            corpus-only baseline and the artifact system, then reports what changed with the
            evidence and the denominator attached. It is read-only: nothing it writes is ever
            indexed or retrievable as knowledge.
          </p>
        </section>
      </div>
    );
  }

  return (
    <div className="page eval-page">
      <header className="page__header">
        <h1>Retrieval quality</h1>
        <div className="page__actions">
          {finished && (
            <Button data-permission="evaluation.manage" onClick={() => removeRun.mutate()} disabled={removeRun.isPending}
              title="Delete operational history; the published report remains in Artifacts">
              Delete run history
            </Button>
          )}
          <Button variant="primary" data-permission="evaluation.manage"
            onClick={() => start.mutate()}
            disabled={start.isPending || live?.status === "running"}
          >
            {live?.status === "running" ? "Running…" : "Run evaluation"}
          </Button>
        </div>
      </header>
        <WikiMeasures />
      <PreviewNotice feature="Retrieval quality" />

      {!data || live?.state !== "ready" ? (
        <QualityState status={live} onRun={() => start.mutate()} running={start.isPending} />
      ) : null}
      <RunProgress status={live} />
      {removeRun.error ? <p role="alert">{String(removeRun.error)}</p> : null}

      {data ? (
        <>
          <section className="section eval-section">
            <h2 className="section__title">Health vector</h2>
            <p className="muted small">
              A vector, deliberately — there is no single “accuracy” score. Every tile carries
              its denominator, and a measurement that could not be made shows as a gap rather
              than as a zero.
            </p>
            <div className="eval-tiles">
              {orderedVector(data.health_vector).map((name) => (
                <Button variant="plain"
                  key={name}
                  className="eval-tiles__item"
                  onClick={() => setOpenMetric(openMetric === name ? null : name)}
                >
                  <HealthTile name={name} entry={data.health_vector[name]} />
                </Button>
              ))}
            </div>
            {openMetric && openCalculation ? (
              <MetricDetail metric={openCalculation} />
            ) : openMetric && detail.isFetching ? (
              <p className="muted small">Loading the calculation…</p>
            ) : openMetric ? (
              <p className="muted small">
                No stored calculation for <code>{openMetricId ?? openMetric}</code> on the
                anchor cohort in this run.
              </p>
            ) : null}
          </section>

          <section className="section eval-section">
            <h2 className="section__title">Hard gates</h2>
            <p className="muted small">
              Evaluated <em>before</em> any score is combined. An ACL leak is not offset by
              good recall, and the arithmetic that would let it be is the arithmetic these sit
              outside of.
            </p>
            <ul className="eval-gates">
              {data.gates.map((gate) => (
                <GateRow key={gate.gate_id} gate={gate} />
              ))}
            </ul>
          </section>

          <section className="section eval-section">
            <h2 className="section__title">Evidence coverage</h2>
            <div className="eval-coverage">
              <p>
                <strong>{data.evidence_coverage.evidenced_queries}</strong> of{" "}
                <strong>{data.evidence_coverage.eligible_queries}</strong> eligible queries
                carried positive or negative outcome evidence, across{" "}
                {data.evidence_coverage.independent_interactions} independent interactions.
              </p>
              {data.evidence_coverage.reasons.length ? (
                <ul className="eval-reasons">
                  {data.evidence_coverage.reasons.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              ) : (
                <p className="muted small">Every sufficiency condition is met.</p>
              )}
            </div>
            <p className="eval-explanation">{data.explanations.end_user}</p>
          </section>

          <section className="section eval-section">
            <h2 className="section__title">Learned versus later</h2>
            <p className="muted small">{data.generalization.note}</p>
            <div className="eval-split">
              <GeneralizationCell
                label="Recall of learned experience"
                metric={data.generalization.learned}
              />
              <GeneralizationCell
                label="Forward generalization"
                metric={data.generalization.temporal_holdout}
              />
              <GeneralizationCell label="Gap" metric={data.generalization.gap} />
            </div>
          </section>

          <section className="section eval-section">
            <h2 className="section__title">Trend</h2>
            <div className="eval-trend__controls">
              {TREND_METRICS.map((metric) => (
                <Button variant="plain"
                  key={metric}
                  type="button"
                  className={`chip ${trendMetric === metric ? "chip--active" : ""}`}
                  onClick={() => setTrendMetric(metric)}
                >
                  {metric.replace(/_/g, " ")}
                </Button>
              ))}
            </div>
            <p className="muted small">
              The anchor cohort, whose membership is frozen. A rolling trend would move for two
              reasons at once and could not separate “the region changed” from “the questions
              changed”.
            </p>
            {trend.data ? <Sparkline points={trend.data.points} /> : <p className="muted">…</p>}
          </section>

          {data.candidate_decisions.length ? (
            <section className="section eval-section">
              <h2 className="section__title">Candidate decisions</h2>
              <ul className="eval-candidates">
                {data.candidate_decisions.map((decision) => (
                  <li key={decision.candidate_id} className={`eval-candidate eval-candidate--${decision.decision}`}>
                    <div className="eval-candidate__head">
                      <code>{decision.candidate_id}</code>
                      <span className="eval-chip">{decision.decision.replace(/_/g, " ")}</span>
                      {decision.applied ? <span className="eval-chip eval-chip--pass">applied</span> : null}
                    </div>
                    <ul className="eval-reasons">
                      {decision.reasons.map((reason, index) => (
                        <li key={index}>{reason}</li>
                      ))}
                    </ul>
                    {decision.note ? <p className="muted small">{decision.note}</p> : null}
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          <section className="section eval-section">
            <h2 className="section__title">Cohorts</h2>
            <p className="muted small">
              Which questions produced these numbers. An empty cohort explains a “not enough
              evidence” far better than the metric can.
            </p>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Purpose</th>
                  <th className="num">Queries</th>
                  <th>Frozen</th>
                </tr>
              </thead>
              <tbody>
                {(cohorts.data?.cohorts ?? []).map((cohort) => (
                  <tr key={cohort.cohort_id}>
                    <td>{cohort.name}</td>
                    <td>{cohort.purpose.replace(/_/g, " ")}</td>
                    <td className="num">{cohort.query_count}</td>
                    <td>{cohort.frozen ? "yes" : "no"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="section eval-section">
            <h2 className="section__title">Limitations</h2>
            <ul className="eval-reasons">
              {data.limitations.unjudged_share !== null ? (
                <li>
                  {(data.limitations.unjudged_share * 100).toFixed(0)}% of the results in the
                  top five were never judged either way.
                </li>
              ) : null}
              {Object.keys(data.limitations.truncated_replays).length ? (
                <li>
                  {Object.keys(data.limitations.truncated_replays).length} cohort/variant pairs
                  were not replayed within this run’s budget.
                </li>
              ) : null}
              {data.limitations.metrics_withheld.map((withheld) => (
                <li key={withheld.metric_id}>
                  <code>{withheld.metric_id}</code> was withheld: {withheld.problems.join(", ")}.
                </li>
              ))}
              {data.snapshot_integrity.incomplete_sections.length ? (
                <li>
                  Snapshot sections that could not be resolved:{" "}
                  {data.snapshot_integrity.incomplete_sections.join(", ")}.
                </li>
              ) : null}
            </ul>
          </section>
        </>
      ) : null}
    </div>
  );
}

function GeneralizationCell({
  label,
  metric,
}: {
  label: string;
  metric: EvaluationMetricResult | null;
}) {
  return (
    <div className="eval-split__cell">
      <div className="eval-split__label">{label}</div>
      <div className="eval-split__value">
        {metric?.result.value === null || metric?.result.value === undefined
          ? "—"
          : metric.result.value >= 0
            ? `+${metric.result.value.toFixed(4)}`
            : metric.result.value.toFixed(4)}
      </div>
      <div className="muted small">
        {metric
          ? metric.result.denominator
            ? `over ${metric.result.denominator} queries`
            : metric.result.status.replace(/_/g, " ")
          : "not computed"}
      </div>
    </div>
  );
}

const STATE_TITLES: Record<string, string> = {
  off: "Evaluation is switched off",
  collecting: "Collecting questions",
  due: "Ready for a batch",
  queued: "A batch is waiting to start",
  running: "A batch is running",
  interrupted: "The last batch was interrupted",
  ready: "Report ready",
  failed: "The last batch failed",
};

function QualityState({
  status,
  onRun,
  running,
}: {
  status: EvaluationStatus | undefined;
  onRun: () => void;
  running: boolean;
}) {
  if (!status?.state) {
    return null;
  }
  const title = STATE_TITLES[status.state] ?? status.state;
  const canRun = status.state !== "running" && status.state !== "queued";
  const counted =
    typeof status.questions === "number" && typeof status.needed === "number"
      ? `${status.questions} of ${status.needed} questions recorded`
      : null;
  return (
    <section className="section eval-section" aria-live="polite">
      <h2 className="section__title">{title}</h2>
      {status.reason ? <p>{status.reason}</p> : null}
      {status.next_step ? <p className="muted small">{status.next_step}</p> : null}
      {counted && status.state !== "ready" ? <p className="muted small">{counted}</p> : null}
      {canRun && status.state !== "ready" ? (
        <Button data-permission="evaluation.manage" onClick={onRun} disabled={running}>
          {status.state === "off" ? "Run one anyway" : "Run a batch now"}
        </Button>
      ) : null}
    </section>
  );
}

function RunProgress({ status }: { status: EvaluationStatus | undefined }) {
  if (!status || status.status === "none") {
    return (
      <section className="section eval-progress">
        <p className="muted">
          No batch has run for this knowledge base yet.
        </p>
      </section>
    );
  }
  const running = status.status === "running";
  const fraction = status.fraction ?? 0;
  const phaseIndex = PHASES.indexOf(String(status.phase ?? ""));
  return (
    <section className={`card eval-progress eval-progress--${status.status}`}>
      <div className="eval-progress__head">
        <span className={`eval-chip eval-chip--${status.status}`}>{status.status}</span>
        <code className="eval-progress__run">{status.run_id}</code>
        {status.mode ? <span className="muted small">{status.mode.replace(/_/g, " ")}</span> : null}
        {status.owner ? <span className="muted small">on {status.owner}</span> : null}
      </div>

      {running ? (
        <>
          <div className="eval-progress__bar" role="progressbar" aria-valuenow={Math.round(fraction * 100)} aria-valuemin={0} aria-valuemax={100}>
            <div className="eval-progress__fill" style={{ width: `${Math.round(fraction * 100)}%` }} />
          </div>
          <ol className="eval-phases">
            {PHASES.map((phase, index) => (
              <li
                key={phase}
                className={
                  index < phaseIndex
                    ? "eval-phase eval-phase--done"
                    : index === phaseIndex
                      ? "eval-phase eval-phase--current"
                      : "eval-phase"
                }
              >
                {phase}
              </li>
            ))}
          </ol>
          <p className="muted small">
            {status.phase_detail ?? status.phase} — {status.completed_units ?? 0} of{" "}
            {status.total_units ?? 0} cohort/variant replays
          </p>
        </>
      ) : null}

      {status.status === "interrupted" ? (
        <p className="eval-progress__note">
          The process running this batch stopped before it finished — it got{" "}
          {status.completed_units ?? 0} of {status.total_units ?? 0} replays in. Running it
          again resumes from there rather than starting over.
        </p>
      ) : null}

      {status.status === "failed" && status.error ? (
        <p className="eval-progress__note">
          Failed: <code>{status.error}</code>. The finished replays are kept, so re-running
          picks up where this attempt stopped.
        </p>
      ) : null}

      {(status.attempts ?? 1) > 1 ? (
        <p className="muted small">
          Attempt {status.attempts}: an earlier attempt was interrupted and this one resumed it.
        </p>
      ) : null}
    </section>
  );
}
