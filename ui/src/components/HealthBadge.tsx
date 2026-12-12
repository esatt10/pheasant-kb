import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { useActivity } from "../activity/ActivityProvider";

/**
 * Whether the API answers.
 *
 * While the activity stream (or its polling fallback) is delivering, the API
 * plainly answers, so the badge asks nothing of its own: a tab with nothing
 * running holds the one stream and no timers. Only while that connection is
 * down does it ask `/health` itself, every 15 s, to say "offline" honestly.
 */
export function HealthBadge() {
  const { connection } = useActivity();
  const delivering = connection === "live" || connection === "polling";
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    enabled: !delivering,
    refetchInterval: delivering ? false : 15000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const ok = delivering || health.data?.status === "ok";
  const label = ok ? "connected" : health.isLoading || connection === "connecting" ? "checking…" : "offline";
  return (
    <span className="health-badge" title={ok ? "API reachable" : "API unreachable"} role="status">
      <span className={`health-badge__dot${ok ? "" : " health-badge__dot--bad"}`} />
      <span className="health-badge__label">{label}</span>
    </span>
  );
}
