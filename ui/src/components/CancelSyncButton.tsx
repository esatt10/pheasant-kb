import { Button } from "./form";
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";
import type { CancelSyncResult } from "../api/types";

export function CancelSyncButton({
  source,
  className = "btn btn--small",
  label = "Cancel sync",
  onCancelled,
}: {
  source: string;
  className?: string;
  label?: string;
  onCancelled?: (result: CancelSyncResult) => void;
}) {
  const queryClient = useQueryClient();
  const [answer, setAnswer] = useState<string | null>(null);
  const cancel = useMutation({
    mutationFn: () => api.cancelSync(source),
    onSuccess: (result) => {
      setAnswer(result.stage === "queued" ? "Cancelled" : "Stopping…");
      for (const key of [["pipelines"], ["pipeline", source], ["index-queue"], ["jobs"], ["sources"]]) {
        queryClient.invalidateQueries({ queryKey: key });
      }
      onCancelled?.(result);
    },
  });
  const error = cancel.error as Error | null;
  const finished = error instanceof ApiError && error.code === "SYNC_NOT_RUNNING";
  return (
    <>
      <Button variant="plain"
        data-permission="sources.manage"
        type="button"
        className={className}
        disabled={cancel.isPending || answer !== null || finished}
        onClick={() => cancel.mutate()}
        title="Stop running and queued syncs for this source. Indexed work is kept."
      >
        {cancel.isPending ? "Cancelling…" : finished ? "Already finished" : (answer ?? label)}
      </Button>
      {error && !finished ? <span className="error small">{error.message}</span> : null}
    </>
  );
}
