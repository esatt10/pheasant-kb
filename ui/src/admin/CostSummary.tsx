import type { ChannelCost, ModelTotals } from "../api/admin";
import { compact, money } from "./UsagePanel";

/**
 * What an extension's model calls cost, drawn the way the Usage tab draws it.
 *
 * The figures are the region's (`services.usage.channel_cost` over the
 * extension's usage channel), so they agree with Admin → Usage → By surface;
 * an extension never computes its own. Money is shown only to whoever operates
 * the region, as on the Usage tab; everyone else sees calls and tokens.
 * Used by the Telemetry tab's extension rows and by each extension's own tab.
 */

const modelTokens = (row: ModelTotals) =>
  row.input_tokens + row.output_tokens + row.cached_input_tokens + row.embedding_tokens;

/** Money, keeping a fraction of a cent visible (one run can cost 0.0031). */
export function costText(value: number | null | undefined, currency: string | null | undefined) {
  if (value === null || value === undefined) return "—";
  if (value === 0 || Math.abs(value) >= 0.01) return money(value, currency ?? null);
  return `${currency ?? ""} ${value.toPrecision(2)}`.trim();
}

export function CostSummary({
  cost,
  label,
  maxModels = 6,
}: {
  cost: ChannelCost | null | undefined;
  /** What the money is for, e.g. "research runs". */
  label: string;
  maxModels?: number;
}) {
  if (!cost) return null;
  if (cost.error)
    return (
      <p className="error small" role="alert">
        Cost could not be read: {cost.error}
      </p>
    );
  if (cost.metered === false)
    return <p className="muted small">{cost.note ?? "Usage metering is off, so nothing is priced."}</p>;
  const totals = cost.totals;
  if (!totals) return null;
  const days = cost.window?.days ?? 1;
  const models = (cost.by_model ?? []).slice(0, maxModels);
  return (
    <div className="cost-summary">
      <div className="stat-row admin-stats">
        <div className="stat">
          <span className="stat__value">
            {cost.cost_visible ? costText(totals.cost, cost.currency) : "—"}
          </span>
          <span className="stat__label">Model cost</span>
          <span className="muted small">
            {cost.cost_visible
              ? `${label}, last ${days === 1 ? "day" : `${days} days`}`
              : "shown to an operator admin"}
          </span>
        </div>
        <div className="stat">
          <span className="stat__value">{compact(totals.model_calls)}</span>
          <span className="stat__label">Model calls</span>
        </div>
        <div className="stat">
          <span className="stat__value">{compact(modelTokens(totals))}</span>
          <span className="stat__label">Tokens</span>
          {totals.cached_input_tokens ? (
            <span className="muted small">{compact(totals.cached_input_tokens)} from cache</span>
          ) : null}
        </div>
      </div>
      {cost.unpriced_models?.length ? (
        <p className="muted small" role="note">
          No price is stated for {cost.unpriced_models.join(", ")}, so the cost leaves out their
          calls. Set prices on the Models tab.
        </p>
      ) : null}
      {models.length ? (
        <div className="table-scroll table-scroll--cards">
          <table className="data-table data-table--cards cost-summary__models">
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col">Kind</th>
                <th scope="col">Calls</th>
                <th scope="col">Tokens</th>
                {cost.cost_visible ? <th scope="col">Cost</th> : null}
              </tr>
            </thead>
            <tbody>
              {models.map((row) => (
                <tr key={`${row.kind}:${row.model}`}>
                  <td data-label="Model" className="mono small">{row.model}</td>
                  <td data-label="Kind">{row.kind}</td>
                  <td data-label="Calls">{compact(row.model_calls)}</td>
                  <td data-label="Tokens">{compact(modelTokens(row))}</td>
                  {cost.cost_visible ? (
                    <td data-label="Cost">{costText(row.cost, cost.currency)}</td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">No model calls in this period.</p>
      )}
      <p className="muted small">
        From the region&apos;s usage ledger (the {cost.channel} channel), priced as Admin → Usage
        prices it. The ledger keeps daily totals, so the period is whole days.
      </p>
    </div>
  );
}
