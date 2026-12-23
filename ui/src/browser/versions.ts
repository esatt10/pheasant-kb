import type { DocumentVersion, PastPages } from "../api/types";
import { dayLabel } from "../chat/trustModel";

export function versionLabel(version: DocumentVersion): string {
  if (version.current) return "Latest";
  const span = `${dayLabel(version.from)} to ${dayLabel(version.to)}`;
  return version.origin === "exa_snapshot" ? `${span} (from Exa)` : span;
}

export function versionKey(version: DocumentVersion): string {
  return version.as_of ?? "latest";
}

export function holds(version: DocumentVersion, asOf: string): boolean {
  return Boolean(version.from && version.from <= asOf && (!version.to || asOf < version.to));
}

function pages(n: number): string {
  return `${n} page${n === 1 ? "" : "s"}`;
}

export function planText(plan: PastPages): string {
  if (!plan.asked) {
    return plan.already_held
      ? "What these pages said on that date is already held."
      : "There is no page here that can be asked for.";
  }
  const left = plan.remaining ? `, then ${pages(plan.remaining)} more in later runs` : "";
  return `${pages(plan.asked)} for about $${plan.estimate_dollars.toFixed(3)} of Exa credit${left}.`;
}

export function resultText(done: PastPages): string {
  const parts = [`${pages(done.stored.length)} added as of ${dayLabel(done.as_of)}`];
  if (done.missing.length) parts.push(`${done.missing.length} not held by Exa for that date`);
  if (done.refused.length) parts.push(`${done.refused.length} left out`);
  if (done.remaining) parts.push(`${done.remaining} still to do`);
  return `${parts.join(", ")}. Cost $${done.cost_dollars.toFixed(3)}.`;
}
