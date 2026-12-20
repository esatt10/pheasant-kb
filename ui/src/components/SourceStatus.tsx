import type { SourceRecord } from "../api/types";

export function SourceStatus({ source }: { source: SourceRecord }) {
  const status = source.last_status ?? "—";
  const health = source.health;
  if (!health || health.percent === null || health.unreadable === 0) {
    return <span>{status}</span>;
  }
  const failed = health.unreadable_sample
    .map((item) => (item.error ? `${item.path}: ${item.error}` : item.path))
    .join("\n");
  const title =
    `${health.readable} of ${health.readable + health.unreadable} readable` +
    (health.dropped ? `; ${health.dropped} dropped since the sync` : "") +
    (failed ? `\n${failed}` : "");
  return (
    <span className={health.status === "degraded" ? "error" : "source-status--partial"} title={title}>
      {status} · {health.percent}%
    </span>
  );
}
