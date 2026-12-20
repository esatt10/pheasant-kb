const KEY = "pheasant.pending-answer";
const HELD_FOR_MS = 60 * 60 * 1000;

export interface PendingAnswer {
  id: string;
  question: string;
  answerId: string;
  askedAt: number;
}

export function newAnswerId(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function rememberPending(pending: PendingAnswer): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(pending));
  } catch {
  }
}

export function forgetPending(id: string): void {
  try {
    const held = pendingAnswer();
    if (!held || held.id === id) sessionStorage.removeItem(KEY);
  } catch {
  }
}

export function pendingAnswer(): PendingAnswer | null {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return null;
    const held = JSON.parse(raw) as Partial<PendingAnswer>;
    if (
      typeof held.id !== "string" ||
      typeof held.question !== "string" ||
      typeof held.answerId !== "string" ||
      typeof held.askedAt !== "number" ||
      Date.now() - held.askedAt > HELD_FOR_MS
    ) {
      sessionStorage.removeItem(KEY);
      return null;
    }
    return held as PendingAnswer;
  } catch {
    return null;
  }
}
