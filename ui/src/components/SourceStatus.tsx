import type { BrowserJob, SourceRecord } from "../api/types";

export function NeedsBrowser({ jobs }: { jobs: BrowserJob[] }) {
  const open = jobs.filter((job) => job.status === "open");
  if (!open.length) return null;
  const pages = open.reduce((total, job) => total + job.pages, 0);
  const sites = open.map((job) => job.site).join(", ");
  return (
    <span
      className="badge source-needs-browser"
      title={`${pages} pages of ${sites} need a sign-in or scripts; open the Pheasant browser extension to read them.`}
    >
      Needs your browser · {pages} {pages === 1 ? "page" : "pages"}
    </span>
  );
}

export function SourceStatus({ source }: { source: SourceRecord }) {
  const status = source.last_status ?? "—";
  const health = source.health;
  const rescue = health?.rescue ? <span className="muted source-rescue"> · {health.rescue.text}</span> : null;
  if (!health || health.percent === null || health.unreadable === 0) {
    return (
      <span>
        {status}
        {rescue}
      </span>
    );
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
      {status} · {health.percent}%{rescue}
    </span>
  );
}
