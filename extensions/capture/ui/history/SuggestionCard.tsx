import { useMutation } from "@tanstack/react-query";
import { Button } from "@pheasant/ui/components/form";
import { historyApi } from "./api";
import { Failure, useRefresh } from "./parts";
import type { Suggestion } from "./types";

export function SuggestionCard({ suggestion }: { suggestion: Suggestion }) {
  const refresh = useRefresh();
  const [kept, other] = suggestion.channels;
  const join = useMutation({
    mutationFn: async () => {
      if (kept && other) await historyApi.edit("channels", other.id, { action: "join", revision: other.revision, into: kept.id });
    },
    onSuccess: refresh,
  });
  const apart = useMutation({ mutationFn: () => historyApi.keepApart(suggestion.id), onSuccess: refresh });
  return (
    <div className="aih-card">
      <p><b>{suggestion.channels.map((channel) => `“${channel.name}”`).join(" and ")} look like the same work</b></p>
      <p className="small muted">They share {suggestion.shared} files and links.</p>
      <div className="aih-actions">
        <Button size="small" variant="primary" pending={join.isPending} onClick={() => join.mutate()}>Join them</Button>
        <Button size="small" pending={apart.isPending} onClick={() => apart.mutate()}>Keep apart</Button>
      </div>
      <Failure error={join.error ?? apart.error} fallback="That change was not saved." />
    </div>
  );
}
