type SignalSource = () => AbortSignal;

let current: SignalSource | null = null;

export function withSignal<T>(source: SignalSource | null, run: () => T): T {
  const previous = current;
  current = source;
  try {
    return run();
  } finally {
    current = previous;
  }
}

export function ambientSignal(): AbortSignal | undefined {
  return current?.();
}
