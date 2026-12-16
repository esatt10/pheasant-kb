/**
 * A write's receipt in two steps: "Received" the moment the server answers
 * it, "Searchable now" only once the source's watermark has passed the
 * write's token (`GET /visibility/wait`, `services/visibility.py`).
 *
 * The second step is decided here, by one rule, and the rule does not take
 * the server's `visible` on its word: the answer must also name this
 * token's sequence number and a watermark at or past it. A receipt that
 * read "Searchable now" while a search could still miss the write would be
 * the one thing it exists to prevent, so a malformed or mismatched answer
 * leaves it at "Received".
 *
 * Pure (type imports only), so `ui/tests/receipt.test.mjs` runs it in Node.
 */

export interface VisibilityToken {
  source_id: string;
  seq: number | null;
  token: string | null;
}

export interface VisibilityAnswer {
  visible: boolean;
  state?: string;
  token?: { source_id: string; seq: number; token: string } | null;
  watermark?: { seq: number; committed_at?: string | null; lance_version?: number | null } | null;
  vectors?: { lance_version?: number | null; ready: boolean } | null;
  links?: { catching_up: boolean; oldest_seconds: number | null } | null;
  waited_seconds?: number;
  timed_out?: boolean;
  sync?: { state?: string | null; status?: string | null } | null;
}

export type ReceiptStage = "sending" | "received" | "searchable" | "unconfirmed" | "removed" | "failed" | "superseded";

export interface Receipt {
  id: string;
  label: string;
  source: string | null;
  knowledgeBase?: string;
  token: VisibilityToken | null;
  /** A background upload's job: its result carries the token. */
  jobId?: string | null;
  stage: ReceiptStage;
  /** Epoch ms the server answered the write. */
  receivedAt: number | null;
  searchableAt: number | null;
  /** Searchable, with its links to other sources still being drawn. */
  catchingUp: boolean;
  detail: string | null;
}

/** True only when `answer` proves the write `token` names is searchable. */
export function passes(answer: VisibilityAnswer | null | undefined, token: VisibilityToken | null): boolean {
  if (!answer || !token || token.seq == null || !token.source_id) return false;
  if (answer.visible !== true || answer.token?.token !== token.token) return false;
  if (!answer.token || answer.token.seq !== token.seq || answer.token.source_id !== token.source_id) return false;
  const mark = answer.watermark;
  if (!mark || typeof mark.seq !== "number" || mark.seq < token.seq) return false;
  return answer.vectors?.ready !== false;
}

/** The receipt after one answer from `GET /visibility/wait`. */
export function advance(receipt: Receipt, answer: VisibilityAnswer, now: number): Receipt {
  if (!receipt.token || answer.token?.token !== receipt.token.token) return receipt;
  if (answer.state === "removed" && answer.vectors?.ready && !answer.visible) {
    return { ...receipt, stage: "removed", catchingUp: false, detail: null };
  }
  if (answer.state === "failed" || answer.state === "superseded") {
    return { ...receipt, stage: answer.state, catchingUp: false, detail: null };
  }
  if (receipt.stage === "searchable") {
    // Only the links can still change: they catch up after the write is searchable.
    return { ...receipt, catchingUp: Boolean(answer.links?.catching_up) && receipt.catchingUp };
  }
  if (passes(answer, receipt.token)) {
    return {
      ...receipt,
      stage: "searchable",
      searchableAt: now,
      catchingUp: Boolean(answer.links?.catching_up),
      detail: null,
    };
  }
  const sync = answer.sync;
  if (answer.timed_out && sync && (sync.status === "failed" || sync.status === "error")) {
    return { ...receipt, stage: "unconfirmed", detail: "Its sync failed; see Activity." };
  }
  return { ...receipt, stage: receipt.stage === "sending" ? "received" : receipt.stage };
}

/** A receipt for a write the server just answered. `token` null: nothing to wait on. */
export function received(
  id: string,
  label: string,
  source: string | null,
  token: VisibilityToken | null | undefined,
  now: number,
  jobId: string | null = null,
): Receipt {
  const usable = token && token.seq != null && token.token ? token : null;
  return {
    id,
    label,
    source,
    token: usable,
    jobId,
    stage: "received",
    receivedAt: now,
    searchableAt: null,
    catchingUp: false,
    detail: usable || jobId ? null : "This server did not number the write; Activity shows its sync.",
  };
}

/** The words on a receipt. */
export function stageLabel(receipt: Receipt): string {
  switch (receipt.stage) {
    case "sending":
      return "Sending…";
    case "received":
      return "Received";
    case "searchable":
      return receipt.catchingUp ? "Searchable now · links catching up" : "Searchable now";
    case "removed": return "Removed";
    case "failed": return "Index update failed";
    case "superseded": return "Superseded";
    case "unconfirmed":
      return "Not searchable yet";
  }
}

/** "4.2 s" from received to searchable, or null. */
export function latency(receipt: Receipt): string | null {
  if (receipt.receivedAt == null || receipt.searchableAt == null) return null;
  const seconds = Math.max(0, receipt.searchableAt - receipt.receivedAt) / 1000;
  return seconds < 60 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds / 60)} min`;
}
