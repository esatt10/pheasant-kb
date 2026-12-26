import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { IndexQueueStatus, QueueTask, ReadyStatus, RegionStatus } from "../api/types";
import { pollWhile } from "../api/polling";

const HEALTH_POLL_MS = 7000;

export function useIndexQueue() {
  return useQuery({
    queryKey: ["index-queue"],
    queryFn: api.indexQueue,
    retry: false,
    refetchInterval: pollWhile<IndexQueueStatus>((data) => (outstanding(data).length > 0 ? 1000 : false)),
    refetchIntervalInBackground: false,
  });
}

export function useReady(watch = false) {
  return useQuery({
    queryKey: ["ready"],
    queryFn: api.ready,
    retry: false,
    refetchInterval: pollWhile<ReadyStatus>((data) => (!watch && data?.status === "ready" ? false : 3000)),
    refetchIntervalInBackground: false,
  });
}

export function useRegionStatus(urgent = false) {
  return useQuery({
    queryKey: ["region-status"],
    queryFn: api.regionStatus,
    retry: false,
    refetchInterval: pollWhile<RegionStatus | null>((data) => (!urgent && regionSettled(data) ? HEALTH_POLL_MS : 3000)),
    refetchIntervalInBackground: false,
  });
}

export function regionSettled(status: RegionStatus | null | undefined): boolean {
  return !status || status.status === "ready";
}

export function outstanding(status: IndexQueueStatus | undefined): QueueTask[] {
  return status?.enabled ? status.tasks : [];
}

export function unlistedWaiting(status: IndexQueueStatus | undefined): number {
  if (!status?.enabled || status.listing !== "unavailable") return 0;
  return Math.max(0, Number(status.depth?.pending ?? 0));
}

export const QUEUE_STATE_LABEL: Record<QueueTask["state"], string> = {
  awaiting_claim: "awaiting an indexer",
  retry_scheduled: "retry scheduled",
  claimed: "indexer claimed",
  claim_lapsed: "claim lapsed",
  dead: "dead-lettered",
};
