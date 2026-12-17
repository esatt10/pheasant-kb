import { useSyncExternalStore } from "react";
import { api, getActiveKnowledgeBase } from "../api/client";
import { advance, received, type Receipt, type VisibilityToken } from "../activity/receipt";

/**
 * The receipts of writes made from this tab: "Received" when the server
 * answers, "Searchable now" once the source's watermark passes the write's
 * token (`activity/receipt.ts` decides; this only asks).
 *
 * Page-level like `state/background.ts`, so a receipt outlives the dialog
 * that made the write, and Activity draws it whichever page is open. Each
 * receipt waits with one bounded `GET /visibility/wait` at a time, and stops
 * asking once it is searchable (or after `GIVE_UP_MS`: Activity's own item
 * still shows the sync).
 */

const WAIT_SECONDS = 10;
const GIVE_UP_MS = 30 * 60_000;
const KEEP = 12;
/** How long a searchable receipt keeps asking whether its links caught up. */
const LINKS_MS = 2 * 60_000;

let receipts: Receipt[] = [];
let snapshot: { receipts: Receipt[] } = { receipts };
const listeners = new Set<() => void>();

function emit(): void {
  snapshot = { receipts };
  listeners.forEach((listener) => listener());
}

function put(next: Receipt): void {
  receipts = receipts.map((receipt) => (receipt.id === next.id ? next : receipt));
  emit();
}

function current(id: string): Receipt | undefined {
  return receipts.find((receipt) => receipt.id === id);
}

function newId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

/** Record a write the server just answered, and follow it to searchable. */
export function trackWrite(write: {
  label: string;
  source: string | null;
  token?: VisibilityToken | null;
  jobId?: string | null;
  removal?: boolean;
  knowledgeBase?: string;
}): string {
  const receipt = received(newId(), write.label, write.source, write.token, Date.now(), write.jobId ?? null);
  receipt.knowledgeBase = write.knowledgeBase ?? getActiveKnowledgeBase();
  if (write.removal) receipt.detail = "Checking that the files have left search.";
  receipts = [receipt, ...receipts].slice(0, KEEP);
  emit();
  void follow(receipt.id);
  return receipt.id;
}

export function dismissReceipt(id: string): void {
  receipts = receipts.filter((receipt) => receipt.id !== id);
  emit();
}

async function tokenFromJob(id: string, jobId: string): Promise<VisibilityToken | null> {
  const started = Date.now();
  while (Date.now() - started < GIVE_UP_MS && current(id)) {
    try {
      const job = await api.job(jobId, current(id)?.knowledgeBase ?? "");
      if (!job.active) {
        const token = (job.result as { visibility?: VisibilityToken | null } | null)?.visibility ?? null;
        if (job.status !== "succeeded") {
          const receipt = current(id);
          if (receipt) put({ ...receipt, stage: "unconfirmed", detail: job.error ?? "The upload did not finish." });
          return null;
        }
        return token;
      }
    } catch {
      /* a lost poll is retried */
    }
    await pause(1000);
  }
  return null;
}

async function follow(id: string): Promise<void> {
  let receipt = current(id);
  if (!receipt) return;
  if (!receipt.token && receipt.jobId) {
    const token = await tokenFromJob(id, receipt.jobId);
    receipt = current(id);
    if (!receipt || receipt.stage === "unconfirmed") return;
    const usable = token && token.seq != null && token.token ? token : null;
    receipt = {
      ...receipt,
      token: usable,
      detail: usable ? null : "Nothing new to index: the source already holds these files.",
    };
    put(receipt);
  }
  const token = receipt.token?.token;
  if (!token) return;
  const started = Date.now();
  while (Date.now() - started < GIVE_UP_MS) {
    receipt = current(id);
    if (!receipt) return;
    const linksSettled = receipt.stage === "searchable" && (!receipt.catchingUp || Date.now() - (receipt.searchableAt ?? 0) > LINKS_MS);
    if (linksSettled || ["unconfirmed", "removed", "failed", "superseded"].includes(receipt.stage)) return;
    try {
      const answer = await api.waitVisible(token, receipt.stage === "searchable" ? 0 : WAIT_SECONDS, receipt.knowledgeBase ?? "");
      const now = current(id);
      if (!now) return;
      put(advance(now, answer, Date.now()));
      if (receipt.stage === "searchable") await pause(3000);
    } catch {
      await pause(2000);
    }
  }
}

function pause(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function useReceipts(): { receipts: Receipt[] } {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => snapshot,
    () => snapshot,
  );
}
