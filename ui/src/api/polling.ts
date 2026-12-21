const TRANSIENT = new Set([408, 429]);

export function isRefusal(error: unknown): boolean {
  if (typeof error !== "object" || error === null || !("status" in error)) return false;
  const { status } = error as { status: unknown };
  return typeof status === "number" && status >= 400 && status < 500 && !TRANSIENT.has(status);
}

export function pollWhile<T>(interval: (data: T | undefined) => number | false) {
  return (query: { state: { data: T | undefined; error: unknown } }): number | false =>
    isRefusal(query.state.error) ? false : interval(query.state.data);
}

export function awaitingFirstAnswer(query: { data: unknown; isError: boolean }): boolean {
  return query.data === undefined && !query.isError;
}
