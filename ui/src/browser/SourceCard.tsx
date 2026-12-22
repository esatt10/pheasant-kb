import type { BrowseFolder, SourceRecord } from "../api/types";
import { useActivity, useSourceSyncReceipt } from "../activity/ActivityProvider";
import { ago } from "../chat/trustModel";
import { Button, Checkbox } from "../components/form";
import { SourceStatus } from "../components/SourceStatus";
import { ProgressBar } from "../components/SyncProgress";
import { colorForNode } from "../graph/graphStyles";
import type { SourceCheck } from "../state/sourceScope";
import { sourceLabel } from "../util/sourceLabel";
import { HealthPill } from "./HealthPill";
import { syncView, type SyncView } from "./sourceSync";

export function SourceCard({
  source,
  metrics,
  counted,
  shownDocuments,
  check,
  readOnly,
  onToggle,
  onOpen,
}: {
  source: SourceRecord;
  metrics?: BrowseFolder;
  counted: boolean;
  shownDocuments: number;
  check: SourceCheck;
  readOnly: boolean;
  onToggle: () => void;
  onOpen: () => void;
}) {
  const { items, startSync, forgetSyncReceipt } = useActivity();
  const sync = syncView({
    source: source.name,
    syncing: source.syncing,
    syncError: source.sync_error,
    lastStatus: source.last_status,
    items,
    receipt: useSourceSyncReceipt(source.name),
  });
  const label = sourceLabel(source.name);
  const count = metrics?.documents ?? 0;
  const busy = sync.state === "running" || sync.state === "queued";
  return (
    <div
      className={`source-item source-card${check === "off" ? "" : " active"}`}
      data-source={source.name}
      data-sync-state={sync.state}
    >
      <label className="source-card__check" title={checkTitle(check, label)}>
        <Checkbox
          checked={check === "on"}
          ref={(box) => {
            if (box) box.indeterminate = check === "partial";
          }}
          onChange={onToggle}
          aria-label={`Ask ${label}`}
          data-telemetry-action="source.select"
        />
      </label>
      <Button variant="plain"
        className="source-item__select"
        onClick={(event) => (event.ctrlKey || event.metaKey ? onToggle() : onOpen())}
        title={`Open ${label}'s folders and files${source.path ? `\n${source.path}` : ""}\nCtrl/⌘-click to ask it`}
      >
        <span className="source-item__top">
          <span className="source-dot" style={{ background: colorForNode("source") }} />
          <span className="source-item__name">{label}</span>
          <span
            className="source-item__count"
            title={counted
              ? `${count.toLocaleString()} indexed documents · ${shownDocuments ? ((100 * count) / shownDocuments).toFixed(1) : "0"}% of the documents shown`
              : "Document counts are loading"}
          >
            {counted ? `${count.toLocaleString()} doc${count === 1 ? "" : "s"}` : "—"}
          </span>
        </span>
        <span className="source-item__meta">
          <span className="pill">{source.type}</span>
          {sync.state === "idle"
            ? source.last_status
              ? metrics ? <span>{source.last_status}</span> : <SourceStatus source={source} />
              : null
            : <SyncMark sync={sync} />}
          <HealthPill health={metrics?.health} />
        </span>
        <span className="source-item__path">
          {source.uploaded_archives?.length ? `Archives: ${source.uploaded_archives.join(", ")}` : source.path}
        </span>
        {sync.state === "running" ? <ProgressBar fraction={sync.fraction} compact /> : null}
      </Button>
      {readOnly ? null : (
        <div className="source-item__actions">
          <Button variant="ghost" size="small" data-permission="sources.manage"
            disabled={busy || sync.state === "unconfirmed"}
            onClick={() => void startSync(source.name)}
            aria-label={`Sync ${label}`}
            title={sync.detail ?? `Read ${label} again and index what changed`}
          >
            {sync.state === "running" ? "syncing…" : sync.state === "queued" ? "queued" : "sync"}
          </Button>
          {sync.state === "unconfirmed" ? (
            <Button variant="ghost" size="small" data-permission="sources.manage"
              onClick={() => forgetSyncReceipt(source.name)}
              aria-label={`Dismiss the unconfirmed sync of ${label}`}
            >
              dismiss
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}

function SyncMark({ sync }: { sync: SyncView }) {
  const when = sync.finishedAt ? ago(sync.finishedAt, Date.now()) : null;
  const tone = sync.state === "failed" || sync.state === "unconfirmed" ? "error" : undefined;
  return (
    <span className={`source-card__sync ${tone ?? ""}`} title={sync.detail ?? undefined} role="status">
      {sync.state === "running" || sync.state === "queued" ? <span className="spinner" /> : null}
      {sync.label}
      {when ? ` ${when}` : ""}
    </span>
  );
}

function checkTitle(check: SourceCheck, label: string): string {
  if (check === "on") return `Stop asking ${label}`;
  if (check === "partial") return `Only part of ${label} is asked. Tick to ask all of it`;
  return `Ask ${label}, beside the sources already ticked`;
}
