import type { Verification } from "../api/types";

/** How a verification reads: "Verified by x until y", or why it no longer holds. */
export function verificationLabel(verification: Verification): string {
  if (verification.state === "needs_recheck") return `Needs re-check (verified by ${verification.by})`;
  if (verification.state === "expired") return `Verification expired (was ${verification.by})`;
  const until = verification.until ? ` until ${new Date(verification.until).toLocaleDateString()}` : "";
  return `Verified by ${verification.by}${until}`;
}
