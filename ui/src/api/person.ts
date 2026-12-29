export const PERSON_KEY = "pheasant.person";
export const PERSON_CHANGED_EVENT = "pheasant:person-changed";
const TOKEN_KEY = "pheasant.api.token";
const KNOWLEDGE_BASE_KEY = "pheasant.knowledge-base";
const ASK_MS = 8_000;

const DEVICE = new Set([
  TOKEN_KEY,
  PERSON_KEY,
  "pheasant.theme",
  "pheasant.nav.collapsed",
  "pheasant.graph.panel",
  "pheasant.keywordReference",
  "pheasant.speech",
  "pheasant.capture-guide",
  "pheasant:layout-version",
]);

export interface Shelf {
  readonly length: number;
  key(index: number): string | null;
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface Who {
  principal?: string | null;
  subject?: string;
  tenant_id?: string;
}

export type Asked = { is: "known"; person: string } | { is: "refused" } | { is: "unreachable" };

interface Tag {
  person: string;
  mark: string;
}

export function personOf(who: Who): string {
  if (!who.principal) return "nobody";
  return [who.tenant_id ?? "", who.subject || who.principal].join("|").toLowerCase();
}

export function markOf(token: string): string {
  if (!token) return "";
  let one = 0x811c9dc5;
  let two = 0x1b873593;
  for (let at = 0; at < token.length; at += 1) {
    const code = token.charCodeAt(at);
    one = Math.imul(one ^ code, 0x01000193) >>> 0;
    two = Math.imul(two ^ (code + at), 0x85ebca6b) >>> 0;
  }
  return `${one.toString(16)}${two.toString(16)}`;
}

export function personalKeys(shelf: Shelf): string[] {
  const found: string[] = [];
  for (let at = 0; at < shelf.length; at += 1) {
    const key = shelf.key(at);
    if (key?.startsWith("pheasant") && !DEVICE.has(key)) found.push(key);
  }
  return found;
}

export function tagOf(shelf: Shelf): Tag | null {
  try {
    const held = JSON.parse(shelf.getItem(PERSON_KEY) ?? "null") as Partial<Tag> | null;
    return typeof held?.person === "string" && typeof held.mark === "string" ? (held as Tag) : null;
  } catch {
    return null;
  }
}

export function forget(shelves: Shelf[]): void {
  for (const shelf of shelves) {
    for (const key of personalKeys(shelf)) shelf.removeItem(key);
    shelf.removeItem(PERSON_KEY);
  }
}

export function needsAsking(shelves: Shelf[], token: string): boolean {
  const mark = markOf(token);
  return shelves.some((shelf) => {
    if (!personalKeys(shelf).length) return false;
    const tag = tagOf(shelf);
    return !token || !tag || tag.mark !== mark;
  });
}

export function settlePerson(shelves: Shelf[], token: string, asked: Asked): boolean {
  const mark = markOf(token);
  let wiped = false;
  for (const shelf of shelves) {
    const tag = tagOf(shelf);
    const theirs = asked.is === "known" ? tag?.person === asked.person : asked.is === "unreachable" && tag?.mark === mark;
    if (!theirs && personalKeys(shelf).length) {
      const chosen = tag ? null : shelf.getItem(KNOWLEDGE_BASE_KEY);
      forget([shelf]);
      if (chosen) shelf.setItem(KNOWLEDGE_BASE_KEY, chosen);
      wiped = true;
    }
    if (asked.is === "known") shelf.setItem(PERSON_KEY, JSON.stringify({ person: asked.person, mark }));
  }
  return wiped;
}

function stamp(held: Shelf[], token: string, asked: Asked): void {
  if (asked.is !== "known") return;
  const tag = JSON.stringify({ person: asked.person, mark: markOf(token) });
  held.forEach((shelf) => shelf.setItem(PERSON_KEY, tag));
}

function shelves(): Shelf[] {
  const found: Shelf[] = [];
  for (const get of [() => window.sessionStorage, () => window.localStorage]) {
    try {
      found.push(get());
    } catch {
    }
  }
  return found;
}

export async function askWho(url: string, token: string): Promise<Asked> {
  const headers = { accept: "application/json", "x-pheasant-modality": "ui", ...(token ? { authorization: `Bearer ${token}` } : {}) };
  const late = new AbortController();
  const timer = setTimeout(() => late.abort(), ASK_MS);
  try {
    const reply = await fetch(url, { headers, signal: late.signal });
    if (reply.status === 401 || reply.status === 403) return { is: "refused" };
    if (!reply.ok) return { is: "unreachable" };
    return { is: "known", person: personOf((await reply.json()) as Who) };
  } catch {
    return { is: "unreachable" };
  } finally {
    clearTimeout(timer);
  }
}

export async function openAs(token: string, ask: () => Promise<Asked>): Promise<void> {
  const held = shelves();
  const settle = async () => {
    if (settlePerson(held, token, await ask())) window.dispatchEvent(new Event(PERSON_CHANGED_EVENT));
  };
  if (needsAsking(held, token)) {
    await settle();
    return;
  }
  void ask().then((asked) => stamp(held, token, asked));
}

export function leave(to = "/"): void {
  const held = shelves();
  forget(held);
  window.addEventListener("pagehide", () => forget(held), { once: true });
  if (to === window.location.href) window.location.reload();
  else window.location.replace(to);
}

export async function changedWhileOpen(token: string, ask: () => Promise<Asked>): Promise<void> {
  const held = shelves();
  const known = held.map(tagOf).find((tag) => tag !== null);
  const asked = await ask();
  if (asked.is !== "known") return;
  if (known && known.person !== asked.person) leave(window.location.href);
  else stamp(held, token, asked);
}

export function reloadIfAnotherPerson(token: () => string): void {
  const opened = markOf(token());
  window.addEventListener("pageshow", (event) => {
    if (event.persisted && markOf(token()) !== opened) window.location.reload();
  });
}
