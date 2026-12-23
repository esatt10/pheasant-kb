import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

export function useJob(jobId: string | null) {
  const job = useQuery({
    queryKey: ["pack-job", jobId],
    queryFn: () => api.job(jobId ?? "", ""),
    enabled: Boolean(jobId),
    refetchInterval: (query) => (["succeeded", "failed"].includes(query.state.data?.status ?? "") ? false : 1_000),
  });
  return {
    running: Boolean(jobId) && !["succeeded", "failed"].includes(job.data?.status ?? ""),
    done: job.data?.status === "succeeded",
    failed: job.data?.status === "failed" ? job.data.error || "It did not finish" : null,
  };
}
