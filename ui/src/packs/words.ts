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
