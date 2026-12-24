import { useMutation } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "../components/form";
import { artifactToast } from "../components/Toast";
import { useSession } from "../state/session";
import { drafts } from "./api";
import { draftScope } from "./model";

export const SHOW_DRAFT_EVENT = "pheasant:show-draft";

export function useOpenDraft(): (id: string) => void {
  const { dispatch } = useSession();
  return (id) => {
    dispatch({ type: "open-draft", id });
    window.dispatchEvent(new Event(SHOW_DRAFT_EVENT));
  };
}

export function OpenAsDraft({
  answerId,
  text,
  question,
  sessionId,
}: {
  answerId?: string | null;
  text: string;
  question: string;
  sessionId?: string | null;
}) {
  const { state } = useSession();
  const open = useOpenDraft();
  const start = useMutation({
    mutationFn: () =>
      drafts.start({
        request: question,
        ...(answerId ? { answer_id: answerId } : { text }),
        conversation_id: state.conversationId,
        ...draftScope(state),
        session_id: sessionId,
      }),
    onSuccess: (draft) => {
      if (draft.home) artifactToast(draft.id, `Draft started in ${draft.home.name}`, draft.home);
      else open(draft.id);
    },
  });
  return (
    <>
      <Button
        size="small"
        data-permission="artifacts.manage"
        pending={start.isPending}
        onClick={() => start.mutate()}
        title="Edit this answer beside the chat, with every sentence checked against its source"
      >
        Open as draft
      </Button>
      {start.isError ? <span className="error small">{serviceErrorMessage(start.error)}</span> : null}
    </>
  );
}

export function DraftCard({ draft }: { draft: { id: string; title: string; form: string; status: string } }) {
  const open = useOpenDraft();
  return (
    <div className="artifact-card">
      <Button className="artifact-card__open" variant="plain" onClick={() => open(draft.id)} title="Open the draft beside the chat">
        <span className="artifact-card__icon" aria-hidden>
          ≡
        </span>
        <span className="artifact-card__text">
          <strong>{draft.title}</strong>
          <span className="muted small">{draft.form}. Open the draft</span>
        </span>
      </Button>
    </div>
  );
}
