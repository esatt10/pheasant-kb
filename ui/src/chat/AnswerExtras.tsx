import { Button } from "../components/form";
import type { ChatAnswer, ConflictSide, EvidenceConflict, ResearchPlan, WorkflowStep } from "../api/types";
import { receiptHeader } from "./trustModel";

export function ageText(seconds: number): string {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} seconds`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const hours = Math.round(minutes / 60);
  if (hours < 36) return `${hours} hour${hours === 1 ? "" : "s"}`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? "" : "s"}`;
}

export function sideDate(side: ConflictSide): string {
  const when = side.modified_at || side.indexed_at;
  return when ? new Date(when).toLocaleDateString() : "date unknown";
}

export function sideName(side: ConflictSide): string {
  const path = side.path ?? side.title ?? side.document ?? "a source";
  return path.split("/").pop() || path;
}

export function ConflictCard({
  pairs,
  onCite,
}: {
  pairs: EvidenceConflict[];
  onCite: (index: number) => void;
}) {
  const open = pairs.filter((pair) => pair.status === "open");
  if (!open.length) return null;
  return (
    <div className="msg__conflicts" role="note" aria-label="Sources that disagree">
      {open.map((pair) => (
        <div key={pair.id} className="msg__conflict">
          <p className="small">
            <strong>Sources disagree</strong> ({pair.label}){pair.claim ? `: ${pair.claim}` : ""}
          </p>
          <ul className="msg__conflict-sides small">
            {(["a", "b"] as const).map((key) => {
              const side = pair[key];
              return (
                <li key={key}>
                  {side.index != null ? (
                    <Button variant="plain" type="button" className="link-button" onClick={() => onCite(side.index as number)}>
                      [{side.index}]
                    </Button>
                  ) : null}{" "}
                  {sideName(side)}, {sideDate(side)}{" "}
                  {pair.newer === key ? <span className="pill pill--accent">newer</span> : null}
                  {side.quote ? (
                    <>
                      {" "}
                      <q className="muted">{side.quote}</q>
                    </>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
}

export function ReuseNote({ answer, onAsk }: { answer: ChatAnswer; onAsk: (text: string) => void }) {
  const reuse = answer.reuse;
  if (!reuse?.hit) return null;
  const sources = reuse.sources ?? 0;
  return (
    <p className="msg__hint">
      Reused · same {sources} source{sources === 1 ? "" : "s"} as {ageText(reuse.age_seconds ?? 0)} ago{" "}
      {answer.question ? (
        <Button size="small"
          type="button"
          onClick={() => onAsk(`@fresh ${answer.question}`)}
          title="Ask this again without the kept answer (reuse: off)"
        >
          Ask fresh
        </Button>
      ) : null}
    </p>
  );
}

function AgentTrace({ steps }: { steps: NonNullable<ChatAnswer["steps"]> }) {
  return (
    <div className="trace">
      <ol className="trace__list">
        {steps.map((step, index) => (
          <li key={`${step.name}-${index}`}>
            <span className="trace__name">{step.name}</span>
            <div className="trace__detail">
              <div>
                {step.detail}
                {step.model ? (
                  <span className="trace__model" title="Model this step used">
                    {step.model}
                  </span>
                ) : null}
              </div>
              <FanoutBreakdown timings={step.fanout_timings} />
            </div>
            <span className="trace__metrics">
              {step.passages > 0 ? (
                <span>{step.passages} {step.name === "read" ? "files" : "passages"}</span>
              ) : null}
              <span>in {step.input_tokens == null ? "—" : step.input_tokens} tokens</span>
              <span>out {step.output_tokens == null ? "—" : step.output_tokens} tokens</span>
              <span>
                {step.duration_seconds == null ? "—" : `${step.duration_seconds.toFixed(3)}s`}
              </span>
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function FanoutBreakdown({ timings }: { timings?: WorkflowStep["fanout_timings"] }) {
  if (!timings?.length) return null;
  return (
    <div className="trace__fanouts">
      {timings.map((timing, index) => {
        const evidence = timing.phase === "facts" || timing.phase === "figures";
        const label =
          timing.phase === "embedding"
            ? `${timing.mode} embeddings · ${timing.query_count ?? 0} queries`
            : evidence
              ? `${timing.mode} · ${timing.phase}`
              : `${timing.mode} · ${timing.query_label ?? `query ${(timing.query_index ?? 0) + 1}`}`;
        return (
          <span className="trace__fanout" key={`${timing.mode}-${timing.phase}-${index}`}>
            <span>{label}</span>
            {timing.passages == null ? null : <span>{timing.passages} passages</span>}
            {timing.phase === "rerank" && timing.failed ? <span>kept search order</span> : null}
            {evidence && timing.items != null ? <span>{timing.items} found</span> : null}
            <span className="trace__fanout-time">{timing.duration_seconds.toFixed(3)}s</span>
          </span>
        );
      })}
    </div>
  );
}

export function TraceCard({ answer }: { answer: ChatAnswer }) {
  const receipt = answer.receipt;
  const steps = answer.steps ?? [];
  if (!receipt && steps.length < 2) return null;
  return (
    <div className="trace-card">
      {receipt ? <p className="trace-card__header">{receiptHeader(receipt, answer.citations ?? [])}</p> : null}
      {steps.length > 1 ? <AgentTrace steps={steps} /> : null}
      {!steps.length && receipt?.steps.length ? (
        <ol className="msg__receipt-steps">
          {receipt.steps.map((step, index) => (
            <li key={index}>
              {step.name ?? "step"}: {step.seconds.toFixed(2)} s
              {step.calls ? `, ${step.calls} call${step.calls === 1 ? "" : "s"}` : ""}
              {step.model ? ` (${step.model})` : ""}
            </li>
          ))}
        </ol>
      ) : null}
      {receipt?.cost?.unpriced_models.length ? (
        <p className="msg__hint">Not priced: {receipt.cost.unpriced_models.join(", ")}</p>
      ) : null}
    </div>
  );
}

function secondsText(value?: number | null): string {
  return value == null ? "" : `${value.toFixed(value < 10 ? 2 : 1)} s`;
}

function counted(entries: Record<string, number>): string {
  return Object.entries(entries)
    .filter(([, n]) => n)
    .map(([why, n]) => `${why} (${n})`)
    .join(", ");
}

export function ResearchPlanCard({ plan }: { plan?: ResearchPlan }) {
  if (!plan) return null;
  const liveCalls = plan.live.reduce((sum, source) => sum + source.calls, 0);
  const held = [counted(plan.held_back), counted(plan.budget.refused)].filter(Boolean).join(", ");
  return (
    <details className="msg__research small">
      <summary className="muted">
        Research: {plan.web.searches} web search{plan.web.searches === 1 ? "" : "es"} ·{" "}
        {plan.web.pages_read} page{plan.web.pages_read === 1 ? "" : "s"} read
        {plan.live.length ? ` · ${liveCalls} live source call${liveCalls === 1 ? "" : "s"}` : ""}
        {` · ${plan.effort} effort`}
        {plan.cost ? ` · $${plan.cost.usd.toFixed(4)}` : ""}
      </summary>
      <ol className="msg__research-steps">
        {plan.steps.map((step, index) => (
          <li key={`s${index}`}>
            {step.name ?? "step"}
            {step.detail ? `: ${step.detail}` : ""}
            {step.seconds != null ? ` · ${secondsText(step.seconds)}` : ""}
            {step.calls ? ` · ${step.calls} call${step.calls === 1 ? "" : "s"}` : ""}
            {step.tokens ? ` · ${step.tokens.toLocaleString()} tokens` : ""}
          </li>
        ))}
        {plan.outside.map((step, index) => (
          <li key={`o${index}`}>
            {step.name}
            {step.detail ? `: ${step.detail}` : ""}
            {step.seconds != null ? ` · ${secondsText(step.seconds)}` : ""}
          </li>
        ))}
      </ol>
      <dl className="msg__receipt-body">
        <dt>Outside calls</dt>
        <dd>
          {plan.budget.calls} of {plan.budget.max_calls} in {secondsText(plan.budget.seconds)} of{" "}
          {secondsText(plan.budget.max_seconds)}
        </dd>
        {plan.live.length ? (
          <>
            <dt>Live sources</dt>
            <dd>
              {plan.live
                .map((source) => `${source.name}: ${source.results} result${source.results === 1 ? "" : "s"}`)
                .join(", ")}
            </dd>
          </>
        ) : null}
        {plan.web.pages_refused ? (
          <>
            <dt>Pages not read</dt>
            <dd>{plan.web.pages_refused}</dd>
          </>
        ) : null}
        {held ? (
          <>
            <dt>Held back</dt>
            <dd>{held}</dd>
          </>
        ) : null}
        {plan.cooling_off.length ? (
          <>
            <dt>Cooling off</dt>
            <dd>{plan.cooling_off.join(", ")}</dd>
          </>
        ) : null}
        {plan.degraded.length ? (
          <>
            <dt>Degraded</dt>
            <dd>{plan.degraded.join("; ")}</dd>
          </>
        ) : null}
      </dl>
    </details>
  );
}
