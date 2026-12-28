import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "../components/form";
import { preparedApi, type PreparedView } from "./api";
import { runningSays } from "./model";

export function PauseBar({ view }: { view: PreparedView }) {
  const client = useQueryClient();
  const pause = useMutation({ mutationFn: preparedApi.pause, onSettled: () => client.invalidateQueries({ queryKey: ["prepared"] }) });
  return (
    <div className="ready__pause">
      <span className="small" role="status">
        {view.paused_for_everyone ? "An Admin paused all agents. " : view.paused ? "Paused for you. " : ""}{runningSays(view)}
      </span>
      <Button size="small" pending={pause.isPending} onClick={() => pause.mutate(!view.paused)}>{view.paused ? "Resume agent" : "Pause agent"}</Button>
      {pause.isError ? <span className="error small" role="alert">{serviceErrorMessage(pause.error)}</span> : null}
    </div>
  );
}
