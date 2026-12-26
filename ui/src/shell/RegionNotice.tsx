import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { regionSettled, useReady, useRegionStatus } from "../hooks/useRegion";
import { formatDuration } from "../components/SyncProgress";
import { Button } from "../components/form";
import { Icon } from "./Icon";
import { dismissedStill, longestWait, noticeKey, queuedSyncs } from "./queueNotice";
import { useActivity } from "../activity/ActivityProvider";
import { usePermissions } from "../state/permissions";

const DISMISSED_KEY = "pheasant.queue-notice.dismissed";

function readDismissed(): string | null {
  try {
    return sessionStorage.getItem(DISMISSED_KEY);
  } catch {
    return null;
  }
}

export function RegionNotice() {
  const [dismissed, setDismissed] = useState(readDismissed);
  const { items, connection, refusal } = useActivity();
  const { can } = usePermissions();
  const streamDown = connection === "offline" || connection === "connecting";
  const ready = useReady(streamDown);
  const notReady = ready.data?.status === "not_ready";
  const region = useRegionStatus(notReady);
  const refetchRegion = region.refetch;
  useEffect(() => {
    if (notReady) void refetchRegion();
  }, [notReady, ready.data?.reason, refetchRegion]);

  if (connection === "refused") {
    return (
      <div className="region-banner region-banner--error" role="alert">
        <span className="region-banner__dot" />
        <span>Activity has stopped updating: {refusal ?? "the region refused the request."}</span>
      </div>
    );
  }

  const readiness = ready.data;
  const waiting = queuedSyncs(items);
  const lapsed = items.filter((item) => item.kind === "sync" && item.active && item.lapsed);
  const dead = items.filter((item) => item.kind === "sync" && item.outcome === "dead" && finishedRecently(item.finished_at));
  const wake = region.data;
  if (wake && !regionSettled(wake) && readiness?.status !== "draining" && readiness?.status !== "standby") {
    const pending = wake.components.filter((part) => part.state !== "ready");
    const tone = wake.status === "unavailable" ? "error" : wake.status === "warming" ? "info" : "warn";
    const title = wake.status === "waking" ? "Waking up" : wake.status === "warming" ? "Warming up" : "Not answering";
    const after =
      wake.status === "waking"
        ? `${wakeDuration(wake.elapsed_seconds)} so far; a wake usually takes about ${wakeDuration(
            wake.typical_seconds,
          )}. Requests that need it may fail until then.`
        : "";
    return (
      <div className={`region-banner region-banner--${tone}`} role="status">
        <span className={`region-banner__dot${wake.status === "unavailable" ? "" : " region-banner__dot--live"}`} />
        <span>
          <b>{title}</b> · {pending.map((part) => `${part.label}: ${part.detail}`).join(" · ")}. {after}
        </span>
      </div>
    );
  }

  if (readiness && readiness.status !== "ready") {
    const text =
      readiness.status === "draining"
        ? `This replica is shutting down (draining for ${formatDuration(
            readiness.draining_for_seconds ?? 0,
          )}). Requests may start failing until another replica answers.`
        : readiness.status === "standby"
          ? "This replica is a standby: another one holds the leader lease, so scheduled and queued work runs there."
          : `This replica is not ready: ${readiness.reason ?? "unknown reason"}.`;
    return (
      <div className={`region-banner region-banner--${readiness.status === "standby" ? "info" : "error"}`} role="status">
        <span className="region-banner__dot" />
        <span>
          <b>Region {readiness.status.replace("_", " ")}.</b> {text}
        </span>
      </div>
    );
  }

  if (wake?.pressure) {
    return (
      <div className={`region-banner region-banner--${wake.pressure.level === "refuse" ? "error" : "warn"}`} role="status">
        <span className="region-banner__dot" />
        <span>{wake.pressure.message}</span>
        {can("security.manage") ? <Link to="/admin?tab=health">See Health</Link> : null}
      </div>
    );
  }

  if (!waiting.length && !lapsed.length && !dead.length) return null;
  const told = [...waiting, ...lapsed, ...dead];
  if (dismissedStill(dismissed, told)) return null;

  const wait = longestWait(waiting);
  let text: string;
  let detail = "";
  if (waiting.length) {
    const what = waiting.length === 1 ? `Sync of ${waiting[0].source ?? waiting[0].label}` : `${waiting.length} syncs`;
    text = `${what} queued${wait === null ? "" : ` for ${formatDuration(wait)}`}`;
    detail = readiness?.indexes_locally === false
      ? "An indexer runs it; this replica only publishes syncs."
      : "No indexer has claimed it yet.";
  } else if (lapsed.length) {
    text = `An indexer stopped responding on ${lapsed.map((item) => item.source ?? item.label).join(", ")}`;
    detail = "The work will be handed to another one.";
  } else {
    text = `${dead.length} sync${dead.length === 1 ? "" : "s"} ran out of attempts`;
    detail = "Fix the cause, then run pheasant queue requeue-dead.";
  }
  const dismiss = () => {
    const key = noticeKey(told);
    setDismissed(key);
    try {
      sessionStorage.setItem(DISMISSED_KEY, key);
    } catch {
    }
  };
  return (
    <div className="region-banner region-banner--warn region-banner--line" role="status">
      <span className={`region-banner__dot${waiting.length ? " region-banner__dot--live" : ""}`} />
      <Link className="region-banner__link" to="/activity" title={detail}>{text}</Link>
      <span className="region-banner__detail">{detail}</span>
      <Button variant="plain" className="region-banner__dismiss" aria-label="Dismiss" onClick={dismiss}>
        <Icon name="close" size={16} />
      </Button>
    </div>
  );
}

function wakeDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const rest = total % 60;
  return rest ? `${Math.floor(total / 60)}m ${rest}s` : `${Math.floor(total / 60)}m`;
}

function finishedRecently(at: string | null): boolean {
  const time = Date.parse(at ?? "");
  return Number.isFinite(time) && Date.now() - time < 30 * 60_000;
}
