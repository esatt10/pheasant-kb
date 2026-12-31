export interface Item {
  kind: string;
  id: string;
  name?: string;
}

export interface SentPage {
  tab: string;
  knowledge_base?: string;
  open?: { kind: string; id: string }[];
  picked?: { kind: string; id: string }[];
}

export interface PageLooks {
  tab: string;
  label: string;
  chips: { kind: string; label: string; id: string; name: string; says: string; picked: boolean }[];
  offers: Offer[];
}

export interface Offer {
  label: string;
  say?: string;
  begin?: string;
  steps?: Record<string, unknown>[];
  set?: string;
}

export interface OpenNow {
  tab: string;
  knowledgeBase: string;
  open: readonly Item[];
  picked: readonly Item[];
  left: ReadonlySet<string>;
}

export interface Chip {
  key: string;
  name: string;
  says: string;
  picked: boolean;
}

export const MOST_ITEMS = 25;
export const MOST_BYTES = 2_048;
export const BASE = "knowledge_base";
export const ASK = "ask";

const TABS: Record<string, string> = { "": ASK, evaluation: "quality", syncs: "activity", config: "admin", boards: "builder" };
const OWN_BOX = new Set(["agent"]);
const EVERYWHERE = new Set(["builder", "workspace"]);

export const keyOf = (item: Pick<Item, "kind" | "id">) => `${item.kind}/${item.id}`;

export function tabOf(pathname: string): string | null {
  const first = pathname.split("/").filter(Boolean)[0] ?? "";
  if (OWN_BOX.has(first)) return null;
  const tab = TABS[first] ?? first.toLowerCase();
  return /^[a-z][a-z0-9_-]{0,39}$/.test(tab) ? tab : null;
}

export const showsBase = (tab: string) => !EVERYWHERE.has(tab);

export function once(items: readonly Item[]): Item[] {
  return [...new Map(items.map((one) => [keyOf(one), one])).values()];
}

const bare = (items: readonly Item[]) => items.map(({ kind, id }) => ({ kind, id }));
const bytes = (page: SentPage) => new TextEncoder().encode(JSON.stringify(page)).length;

export function sentPage(now: OpenNow, items = true): SentPage {
  const page: SentPage = { tab: now.tab };
  if (now.knowledgeBase && !now.left.has(BASE)) page.knowledge_base = now.knowledgeBase;
  if (!items || (now.left.has(BASE) && now.knowledgeBase)) return page;
  const kept = (all: readonly Item[]) => bare(once(all).filter((one) => !now.left.has(keyOf(one))));
  const picked = kept(now.picked).slice(0, MOST_ITEMS);
  const room = MOST_ITEMS - picked.length;
  const open = room ? kept(now.open).slice(-room) : [];
  while (picked.length + open.length && bytes({ ...page, open, picked }) > MOST_BYTES) (picked.length ? picked : open).pop();
  if (open.length) page.open = open;
  if (picked.length) page.picked = picked;
  return page;
}

export function chipsOf(page: SentPage, looks: PageLooks | undefined, known: readonly Item[], base: string): Chip[] {
  const told = new Map((looks?.chips ?? []).map((one) => [keyOf(one), one]));
  const names = new Map(known.map((one) => [keyOf(one), one.name]));
  const chip = (item: { kind: string; id: string }, picked: boolean): Chip => {
    const key = keyOf(item);
    const seen = told.get(key);
    return { key, name: seen?.name ?? names.get(key) ?? item.id, says: seen?.says ?? "", picked };
  };
  return [
    ...(page.knowledge_base ? [{ key: BASE, name: base || page.knowledge_base, says: "the knowledge base you have open", picked: false }] : []),
    ...(page.open ?? []).map((one) => chip(one, false)),
    ...(page.picked ?? []).map((one) => chip(one, true)),
  ];
}

export function aboutSays(label: string, chips: readonly Chip[]): string {
  const named = chips.filter((one) => one.key !== BASE);
  const picked = named.filter((one) => one.picked);
  const shown = picked.length ? picked : named.slice(-1);
  if (!shown.length) return label;
  return shown.length > 3 ? `${label}: ${shown.length} picked` : `${label}: ${shown.map((one) => one.name).join(", ")}`;
}

export function touchedCss(keys: readonly string[]): string {
  return keys.map((key) => `[data-item="${key.replace(/["\\]/g, "\\$&").replace(/[\n\r<]/g, " ")}"]`).join(",\n");
}
