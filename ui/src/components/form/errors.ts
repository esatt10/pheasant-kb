const GENERIC = "Something went wrong. Try again.";

export function serviceErrorMessage(error: unknown, fallback: string = GENERIC): string {
  if (error === null || error === undefined) return fallback;
  if (typeof error === "string") return error.trim() || fallback;
  if (error instanceof Error) return error.message.trim() || fallback;
  if (typeof error === "object" && "message" in error) {
    const message = (error as { message: unknown }).message;
    if (typeof message === "string" && message.trim()) return message;
  }
  return fallback;
}

export interface MutationLike {
  isPending: boolean;
  error: unknown;
}

export function mutationState(mutation: MutationLike, fallback?: string): { pending: boolean; error: string | undefined } {
  return {
    pending: mutation.isPending,
    error: mutation.error === null || mutation.error === undefined ? undefined : serviceErrorMessage(mutation.error, fallback),
  };
}
