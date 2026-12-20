import type { Verification } from "../api/types";

export function verificationLabel(verification: Verification): string {
  if (verification.state === "needs_recheck") return `Needs re-check (verified by ${verification.by})`;
  if (verification.state === "expired") return `Verification expired (was ${verification.by})`;
  const until = verification.until ? ` until ${new Date(verification.until).toLocaleDateString()}` : "";
  return `Verified by ${verification.by}${until}`;
}
