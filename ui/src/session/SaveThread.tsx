import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { atHome } from "../api/home";
import { artifactToast } from "../components/Toast";
import { Button, serviceErrorMessage } from "../components/form";
import { savedMessage } from "../sources/composed";
import type { ChatTurn } from "../state/session";

export function SaveThread({ id, turns, onSaved }: { id: string; turns: ChatTurn[]; onSaved?: (id: string) => void }) {
  const client = useQueryClient();
  const answered = turns.filter((turn) => turn.answer);
  const save = useMutation({
    mutationFn: () =>
      atHome((headers) => api.saveArtifact({
        kind: "thread",
        conversation_id: id,
        turns: answered.map((turn) => ({
          question: turn.question,
          answer: turn.answer,
          answer_id: turn.answerId,
          visual: turn.drawn?.visual?.status === "ok" ? turn.drawn.visual : undefined,
        })),
      }, headers)),
    onSuccess: (saved) => {
      void client.invalidateQueries({ queryKey: ["artifacts"] });
      if (!saved.home) onSaved?.(saved.id);
      artifactToast(saved.id, savedMessage("Thread saved", saved.source), saved.home);
    },
  });
  if (!answered.length) return null;
  return (
    <>
      <Button size="small" data-permission="artifacts.manage" onClick={() => save.mutate()} disabled={save.isPending} title="Keep this conversation -- every question, answer, source and trace -- as one artifact">
        {save.isPending ? "Saving…" : save.isSuccess ? "Thread saved" : "Save thread"}
      </Button>
      {save.isError ? <span className="error small">{serviceErrorMessage(save.error)}</span> : null}
    </>
  );
}
