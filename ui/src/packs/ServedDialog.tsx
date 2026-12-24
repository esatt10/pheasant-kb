import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { KnowledgeBaseEntry } from "../api/knowledgeBases";
import { serving } from "../api/serving";
import { Button, Checkbox } from "../components/form";
import { nextLine } from "./words";
import "./packs.css";

export function ServedDialog({ entry, onClose }: { entry: KnowledgeBaseEntry; onClose: () => void }) {
  const queryClient = useQueryClient();
  const again = () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  const change = useMutation({ mutationFn: (wanted: { in_workspace_search?: boolean; keep_words?: boolean }) => serving.settings(entry.id, wanted), onSuccess: again });
  const leave = useMutation({
    mutationFn: () => serving.leave(entry.id),
    onSuccess: async () => {
      await again();
      onClose();
    },
  });
  const failure = (change.error ?? leave.error) as Error | null;
  const served = entry.served;
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal modal--narrow packs" role="dialog" aria-modal="true" aria-label={`${entry.name}, served to you`} onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>{entry.name}</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        <p className="small">
          {served?.by ? `Served by ${served.by}. ` : ""}Your question leaves this workspace; secrets are taken out first. An answer you save keeps the passages it quotes and the date they were read. They are checked again when you open it, and a statement whose source has changed is marked as no longer provable.
        </p>
        {served?.next ? <p className="small">{nextLine(served.next)}</p> : null}
        <Checkbox checked={Boolean(served?.in_workspace_search)} disabled={change.isPending} onChange={(event) => change.mutate({ in_workspace_search: event.target.checked })} label="Ask it when searching the whole workspace" />
        <Checkbox checked={Boolean(served?.keep_words)} disabled={change.isPending} onChange={(event) => change.mutate({ keep_words: event.target.checked })} label="Let them keep the words of our questions" />
        {failure ? <p className="error" role="alert">{failure.message}</p> : null}
        <footer className="modal__footer">
          <Button onClick={onClose}>Close</Button>
          <Button pending={leave.isPending} onClick={() => leave.mutate()}>Stop using it</Button>
        </footer>
      </div>
    </div>
  );
}
