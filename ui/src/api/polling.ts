const TRANSIENT = new Set([408, 429]);
const IDLE_AFTER_MS = 120_000;
const IDLE_FACTOR = 4;
const IDLE_FLOOR_MS = 15_000;
const SLOW_FACTOR = 3;
const SLOW_CEILING_MS = 60_000;

const durations = new Map<string, number>();
let lastInput = Date.now();

if (typeof window !== "undefined") {
  const seen = () => { lastInput = Date.now(); };
  for (const name of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "focus"]) {
    window.addEventListener(name, seen, { passive: true, capture: true });
  }
}

export function isIdle(now = Date.now()): boolean {
  return now - lastInput > IDLE_AFTER_MS;
}

export function noteDuration(queryHash: string, ms: number): void {
  if (durations.size > 500) durations.clear();
  durations.set(queryHash, ms);
}

export function paced(base: number, tookMs = 0, idle = false): number {
  const slow = Math.max(base, Math.min(tookMs * SLOW_FACTOR, SLOW_CEILING_MS));
  return idle ? Math.max(slow * IDLE_FACTOR, IDLE_FLOOR_MS) : slow;
}

export function isRefusal(error: unknown): boolean {
  if (typeof error !== "object" || error === null || !("status" in error)) return false;
  const { status } = error as { status: unknown };
  return typeof status === "number" && status >= 400 && status < 500 && !TRANSIENT.has(status);
}

export function pollWhile<T>(interval: (data: T | undefined) => number | false) {
  return (query: { queryHash?: string; state: { data: T | undefined; error: Error | null } }): number | false => {
    if (isRefusal(query.state.error)) return false;
    const base = interval(query.state.data);
    return base === false ? false : paced(base, durations.get(query.queryHash ?? "") ?? 0, isIdle());
  };
}

export function pollEvery(base: number) {
  return pollWhile<any>(() => base);
}

export function awaitingFirstAnswer(query: { data: unknown; isError: boolean }): boolean {
  return query.data === undefined && !query.isError;
}
