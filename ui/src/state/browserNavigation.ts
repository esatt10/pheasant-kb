import type { MediaPlace } from "../api/media";

export interface OpenFile {
  place?: MediaPlace | null;
  source: string;
  path: string;
  chunkId?: string | null;
  anchor?: string | null;
  passage?: string | null;
  highlights?: readonly string[] | null;
  awaitIndex?: boolean;
  asOf?: string | null;
}

export interface BrowserState {
  open: boolean;
  source: string | null;
  path: string;
  file: OpenFile | null;
  reveal?: number;
}

export type BrowserNavigation = "link" | "within";

function nextReveal(browser: BrowserState, how: BrowserNavigation): number | undefined {
  return how === "link" ? (browser.reveal ?? 0) + 1 : browser.reveal;
}

export function browseFolder(
  browser: BrowserState,
  source: string | null,
  path: string,
  how: BrowserNavigation,
): BrowserState {
  const keep = how === "within" && browser.file !== null && browser.file.source === source;
  return { open: true, source, path, file: keep ? browser.file : null, reveal: nextReveal(browser, how) };
}

export function browseFile(browser: BrowserState, file: OpenFile, how: BrowserNavigation): BrowserState {
  const slash = file.path.lastIndexOf("/");
  return {
    open: true,
    source: file.source,
    path: slash > 0 ? file.path.slice(0, slash) : "",
    file,
    reveal: nextReveal(browser, how),
  };
}
