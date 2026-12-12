import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ChatAnswer, SuggestedQuestion } from "../api/types";

/**
 * Ask as you add: files added from the composer are read for the next
 * question at once, before they are indexed (`services/attachments.py`), and
 * the answer is checked against the index once they are. Each source's guide
 * supplies questions to start with and to ask next (`services/source_guides.py`).
 */

/** The largest file read now; anything bigger is added and answered once indexed. */
export const READ_NOW_MAX_BYTES = 10 * 1024 * 1024;

/** How often a pending answer asks whether its attachments are indexed yet. */
const CONFIRM_POLL_MS = 5000;
/** How long to keep asking: a sync that takes longer leaves the answer as read. */
const CONFIRM_GIVE_UP_MS = 15 * 60 * 1000;

export interface PendingAttachment {
  receipt_id: string;
  relative_path: string;
}

function toBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error(`Could not read ${file.name}`));
    reader.onload = () => {
      const url = String(reader.result ?? "");
      resolve(url.slice(url.indexOf(",") + 1));
    };
    reader.readAsDataURL(file);
  });
}

/**
 * Send the files small enough to read now to `POST /assistant/attachments`.
 * Returns what was added and the files left for the caller's background
 * upload (too large to read now).
 */
export async function attachFiles(
  files: File[],
): Promise<{ added: PendingAttachment[]; rejected: string[]; tooLarge: File[] }> {
  const small = files.filter((file) => file.size <= READ_NOW_MAX_BYTES);
  const tooLarge = files.filter((file) => file.size > READ_NOW_MAX_BYTES);
  if (small.length === 0) return { added: [], rejected: [], tooLarge };
  const documents = await Promise.all(
    small.map(async (file) => ({
      // A dropped folder keeps its path, as the drop zone's uploads do.
      relative_path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
      text: await toBase64(file),
    })),
  );
  const result = await api.attach(documents);
  return {
    added: result.accepted.map((r) => ({ receipt_id: r.receipt_id, relative_path: r.relative_path })),
    rejected: (result.rejected ?? []).map((r) => `${r.relative_path}${r.reason ? `: ${r.reason}` : ""}`),
    tooLarge,
  };
}

/** The files waiting to go with the next question, each removable. */
export function AttachmentChips({
  attachments,
  onRemove,
}: {
  attachments: PendingAttachment[];
  onRemove: (receiptId: string) => void;
}) {
  if (attachments.length === 0) return null;
  return (
    <div className="attachment-chips" aria-label="Files for the next question">
      {attachments.map((attachment) => (
        <span
          key={attachment.receipt_id}
          className="pill pill--accent scope-pill attachment-chip"
          title={`${attachment.relative_path} is read for your next question, before it is indexed`}
        >
          {attachment.relative_path}
          <button
            type="button"
            className="scope-pill__clear"
            onClick={() => onRemove(attachment.receipt_id)}
            aria-label={`Don't ask about ${attachment.relative_path}`}
            title="Leave this file out of the next question (it stays added)"
          >
            ✕
          </button>
        </span>
      ))}
    </div>
  );
}

/** Starter questions from the sources' guides, or `fallback` while none are known. */
export function useStarterQuestions(enabled: boolean, fallback: string[]): string[] {
  const starters = useQuery({
    queryKey: ["assistant-suggestions"],
    queryFn: api.suggestions,
    enabled,
    staleTime: 60_000,
    retry: false,
  });
  const found = (starters.data?.questions ?? []).map((q) => q.question);
  return found.length > 0 ? found : fallback;
}

/** Questions to ask next, from the guides of the sources this answer cited. */
export function NextQuestions({
  suggestions,
  onAsk,
}: {
  suggestions: SuggestedQuestion[] | undefined;
  onAsk: (text: string) => void;
}) {
  if (!suggestions || suggestions.length === 0) return null;
  return (
    <div className="next-questions" aria-label="Ask next">
      {suggestions.map((s) => (
        <button
          key={s.question}
          type="button"
          className="suggestion suggestion--small"
          onClick={() => onAsk(s.question)}
          title={`From the guide to ${s.source}`}
        >
          {s.question}
        </button>
      ))}
    </div>
  );
}

/**
 * The attachments' line under an answer that read them before indexing. While
 * pending it asks every few seconds whether they are indexed; then the answer
 * is confirmed by the index or replaced with the one the index gives.
 */
export function AttachmentStatus({
  answer,
  sessionId,
  conversationId,
  onUpdated,
}: {
  answer: ChatAnswer;
  sessionId: string | null;
  conversationId: string | null;
  onUpdated: (answer: ChatAnswer) => void;
}) {
  const attachments = answer.attachments ?? [];
  const initial = answer.confirmation?.status ?? null;
  const [status, setStatus] = useState<"pending" | "confirmed" | "updated" | "stopped" | null>(initial);
  const [error, setError] = useState<string | null>(null);
  const updated = useRef(onUpdated);
  updated.current = onUpdated;

  useEffect(() => {
    if (initial !== "pending") return;
    const receipts = attachments.map((a) => a.receipt_id);
    const started = Date.now();
    let stopped = false;
    let timer: number | undefined;
    const check = async () => {
      if (stopped) return;
      try {
        const result = await api.confirmAttachments({
          question: answer.question,
          attachments: receipts,
          cited: answer.confirmation?.cited ?? [],
          session_id: sessionId,
          conversation_id: conversationId,
        });
        if (stopped) return;
        if (result.status === "pending") {
          if (Date.now() - started > CONFIRM_GIVE_UP_MS) setStatus("stopped");
          else timer = window.setTimeout(check, CONFIRM_POLL_MS);
          return;
        }
        setStatus(result.status);
        if (result.status === "updated" && result.answer) {
          updated.current({ ...result.answer, confirmation: { status: "updated" } });
        }
      } catch (failure) {
        if (stopped) return;
        setError((failure as Error).message);
        setStatus("stopped");
      }
    };
    timer = window.setTimeout(check, CONFIRM_POLL_MS);
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
    };
    // Once per answer: the question and its receipts do not change.
  }, [answer.question, initial]);

  if (attachments.length === 0) return null;
  const names = attachments.map((a) => a.relative_path).join(", ");
  const unread = attachments.filter((a) => a.state === "waiting");
  let line: string;
  if (status === "pending") line = `Read ${names} before indexing; checking against the index once it is indexed…`;
  else if (status === "confirmed") line = `Confirmed by the index: ${names}.`;
  else if (status === "updated") line = `Answered again now that ${names} is indexed.`;
  else if (status === "stopped") line = `Read ${names} before indexing; not yet checked against the index.`;
  else line = `Asked about ${names}.`;
  return (
    <p className="msg__hint attachment-status" role="status">
      {line}
      {unread.length > 0 ? ` ${unread.map((a) => a.relative_path).join(", ")} will be answered once indexed.` : ""}
      {error ? <span className="error small"> {error}</span> : null}
    </p>
  );
}
