import { useEffect } from "react";
import { Link } from "react-router-dom";
import { regionSettled, useReady, useRegionStatus } from "../hooks/useRegion";
import { formatDuration } from "../components/SyncProgress";
import { useActivity } from "../activity/ActivityProvider";

/**
 * One line under the top bar whenever the region is not simply "ready with
 * nothing stuck", and nothing otherwise. It replaces the region banner.
 *
 * Waking, warming, draining and standby are said here, as before. Work
 * waiting for an indexer is read from Activity (no poll of its own) and
 * says so in one line that opens Activity, where each item shows where it
 * stands. The case that matters most is still the pre-claim interval: on a
 * role-split region pressing Sync publishes a task, and until an indexer
 * claims it nothing else on the page changes.
 */
export function RegionNotice() {
  const { items, connection } = useActivity();
  const streamDown = connection === "offline" || connection === "connecting";
  const ready = useReady(streamDown);
  const notReady = ready.data?.status === "not_ready";
  const region = useRegionStatus(notReady);
  const refetchRegion = region.refetch;
  useEffect(() => {
    if (notReady) void refetchRegion();
  }, [notReady, ready.data?.reason, refetchRegion]);

  const readiness = ready.data;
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

  const waiting = items.filter((item) => item.active && item.state === "waiting" && !item.retry);
  const lapsed = items.filter((item) => item.active && item.lapsed);
  const dead = items.filter((item) => item.outcome === "dead" && finishedRecently(item.finished_at));
  if (!waiting.length && !lapsed.length && !dead.length) return null;

  const oldest = Math.max(0, ...waiting.map((item) => item.waiting_seconds ?? 0));
  let text: string;
  if (waiting.length) {
    const what = waiting.length === 1 ? `A sync of ${waiting[0].source ?? waiting[0].label}` : `${waiting.length} syncs`;
    const publishes = readiness?.indexes_locally === false;
    text = `${what} ${waiting.length === 1 ? "is" : "are"} queued for an indexer · waiting ${formatDuration(oldest)}. ${
      publishes ? "This replica publishes syncs rather than running them." : "No indexer has claimed it yet."
    }`;
  } else if (lapsed.length) {
    text = `An indexer stopped responding on ${lapsed.map((item) => item.source ?? item.label).join(", ")}; the work will be handed to another one.`;
  } else {
    text = `${dead.length} sync${dead.length === 1 ? "" : "s"} ran out of attempts. Fix the cause, then run pheasant queue requeue-dead.`;
  }
  return (
    <div className="region-banner region-banner--warn" role="status">
      <span className={`region-banner__dot${waiting.length ? " region-banner__dot--live" : ""}`} />
      <span>{text}</span>
      <Link className="btn btn--small" to="/activity">
        Open Activity
      </Link>
    </div>
  );
}

/** Minutes and seconds: a wake is about a minute and a half, which "1m" undersells. */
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
