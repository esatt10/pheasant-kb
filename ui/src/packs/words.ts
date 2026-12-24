export interface NextStep {
  action: string;
  who: string | string[];
  url?: string;
  sources?: string[];
}

export interface LeftOut {
  source?: string;
  code: string;
  reason: string;
  documents?: number | null;
  owner?: string;
  request?: string | null;
}

export function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${Math.round(bytes / 1024)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

export function count(value: number | null | undefined, one: string, many = `${one}s`): string {
  const held = value ?? 0;
  return `${held.toLocaleString("en-US")} ${held === 1 ? one : many}`;
}

export function whoLine(who: string | string[]): string {
  return Array.isArray(who) ? who.join(", ") : who;
}

export function nextLine(next: NextStep | null | undefined): string | null {
  if (!next) return null;
  const who = whoLine(next.who);
  return who === "nobody" ? sentence(next.action) : `${sentence(next.action)} (${who})`;
}

export function sentence(text: string): string {
  return text ? text[0].toUpperCase() + text.slice(1) : text;
}

export function canAllow(entry: LeftOut): boolean {
  return entry.code === "ORIGIN_NEEDS_APPROVAL" && Boolean(entry.source) && !entry.owner;
}

export function leftOutLine(entry: LeftOut): string {
  const files = entry.documents ? ` (${count(entry.documents, "document")})` : "";
  const asked = entry.request === "waiting" ? " · asked, waiting" : entry.request === "declined" ? " · declined" : "";
  return `${sentence(entry.reason)}${files}${asked}`;
}

export function modelLine(model: { usable: boolean; match: boolean; to_embed: number; passages: number; cost_usd?: number | null }): string {
  if (!model.usable) return "Text only: this workspace has no embedding model. Search works by keyword and graph.";
  if (model.match) return "Its meaning search works here as it is.";
  const price = typeof model.cost_usd === "number" ? `, about $${model.cost_usd.toFixed(2)}` : "";
  return `${count(model.to_embed, "passage")} will be prepared for your model${price}. Keyword search works at once.`;
}

export function placeBody(place: string): { path?: string; urls?: string[] } {
  const held = place.trim();
  return /^https?:\/\//i.test(held) ? { urls: held.split(/[\s,]+/).filter(Boolean) } : { path: held };
}

export function shareSummary(sharing: { pack: { allowed: boolean }; serve: { allowed: boolean } }): string {
  if (sharing.pack.allowed && sharing.serve.allowed) return "Sharing: packs and serving";
  if (sharing.pack.allowed) return "Sharing: packs only";
  if (sharing.serve.allowed) return "Sharing: serving only";
  return "Sharing: stays here";
}

export interface HeldPack {
  mode: string;
  status: string;
  version?: number | null;
}

export function badgeLine(pack: HeldPack): string {
  const version = pack.version ? ` · version ${pack.version}` : "";
  if (pack.mode === "subscribe") return `Subscribed${version}`;
  if (pack.mode === "mount") return `Mounted · read-only${version}`;
  return "Opened from a pack";
}

const QUIET = ["ready", "redaction applied"];

export function needsAttention(pack: HeldPack): boolean {
  return !QUIET.includes(pack.status);
}

export type StatusAction = {
  label: string;
  action: { action: "check" } | { action: "update"; accept_worse?: boolean };
};

export function statusAction(status: string): StatusAction | null {
  switch (status) {
    case "update ready":
    case "catching up":
      return { label: "Update now", action: { action: "update" } };
    case "update waiting":
      return { label: "Try again", action: { action: "update" } };
    case "update held":
      return { label: "Take it anyway", action: { action: "update", accept_worse: true } };
    case "stale":
    case "can't confirm latest":
      return { label: "Check again", action: { action: "check" } };
    default:
      return null;
  }
}

export function endLine(ends: string, atEnd?: string | null): string {
  const day = new Date(`${ends.slice(0, 10)}T00:00:00`).toLocaleDateString();
  return atEnd === "lock" ? `Ends ${day}, then it closes.` : `Ends ${day}, then the last version stays without updates.`;
}

const GRANT_STATUS: Record<string, string> = {
  draft: "waiting for you",
  invited: "invited",
  expired: "invitation expired",
  accepted: "accepted, waiting for you",
  active: "confirmed",
  paused: "paused",
  ended: "ended",
};

export function grantStatus(status: string): string {
  return GRANT_STATUS[status] ?? status;
}

export function grantLine(grant: {
  mode: string;
  sources: string[];
  limits: { per_minute: number; share: number };
  ends_at: string | null;
  asked: { questions: number };
}): string {
  const what = grant.mode === "answers" ? "answers only" : "short passages";
  const ends = grant.ends_at ? ` · until ${new Date(grant.ends_at).toLocaleDateString()}` : "";
  return `${count(grant.sources.length, "source")} · ${what} · ${grant.limits.per_minute} a minute · ${count(grant.asked.questions, "question")} asked${ends}`;
}

export const OPEN_MODES = [
  { value: "copy", label: "Copy", says: "Yours to edit. It does not change when the publisher's does." },
  { value: "mount", label: "Mount", says: "Read-only, exactly as published. Your notes sit beside it." },
  { value: "subscribe", label: "Subscribe", says: "Read-only and kept up to date. Your notes sit beside it." },
] as const;
