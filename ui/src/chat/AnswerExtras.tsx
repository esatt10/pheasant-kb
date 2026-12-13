import type { AnswerReceipt, ChatAnswer, ConflictSide, EvidenceConflict } from "../api/types";

/** "3 minutes", "2 hours": how long ago a kept answer was written. */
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

/**
 * The cited sources that disagree, both sides with their dates. Checked by the
 * region after the answer was written (`services.conflicts`); decided in
 * Admin → Answers, over MCP `conflicts` or `POST /conflicts/{id}/resolve`.
 */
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
                    <button type="button" className="link-button" onClick={() => onCite(side.index as number)}>
                      [{side.index}]
                    </button>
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

/** "Reused · same 4 sources as 3 minutes ago", with a way to ask anew. */
export function ReuseNote({ answer, onAsk }: { answer: ChatAnswer; onAsk: (text: string) => void }) {
  const reuse = answer.reuse;
  if (!reuse?.hit) return null;
  const sources = reuse.sources ?? 0;
  return (
    <p className="msg__hint">
      Reused · same {sources} source{sources === 1 ? "" : "s"} as {ageText(reuse.age_seconds ?? 0)} ago{" "}
      {answer.question ? (
        <button
          type="button"
          className="btn btn--small"
          onClick={() => onAsk(`@fresh ${answer.question}`)}
          title="Ask this again without the kept answer (reuse: off)"
        >
          Ask fresh
        </button>
      ) : null}
    </p>
  );
}

/** What this answer took; cost appears only for an operator (the server decides). */
export function ReceiptPopover({ receipt }: { receipt?: AnswerReceipt }) {
  if (!receipt) return null;
  const tokens = receipt.input_tokens + receipt.output_tokens;
  return (
    <details className="msg__receipt small">
      <summary className="muted">
        {receipt.seconds.toFixed(1)} s · {receipt.model_calls} model call
        {receipt.model_calls === 1 ? "" : "s"}
        {tokens ? ` · ${tokens.toLocaleString()} tokens` : ""}
        {receipt.cost ? ` · $${receipt.cost.usd.toFixed(4)}` : ""}
      </summary>
      <dl className="msg__receipt-body">
        <dt>Input tokens</dt>
        <dd>
          {receipt.input_tokens.toLocaleString()}
          {receipt.cached_share != null
            ? ` (${Math.round(receipt.cached_share * 100)}% from the provider's cache)`
            : ""}
        </dd>
        <dt>Output tokens</dt>
        <dd>{receipt.output_tokens.toLocaleString()}</dd>
        {receipt.cost?.unpriced_models.length ? (
          <>
            <dt>Not priced</dt>
            <dd>{receipt.cost.unpriced_models.join(", ")}</dd>
          </>
        ) : null}
      </dl>
      {receipt.steps.length ? (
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
    </details>
  );
}
