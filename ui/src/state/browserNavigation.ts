/**
 * Where the taxonomy view goes when something asks it to show a folder or a
 * file. Pure, so `tests/browser-navigation.test.mjs` can hold it.
 *
 * Two kinds of request, and they want opposite things from what is already
 * open. A *link* -- an artifact's Folder, a source's browse, a citation, the
 * graph's Open file, an `@taxonomy` listing -- names a place, and the view
 * must show that place: the file left open from before is closed, and
 * `reveal` moves so the view clears its filter and scrolls to what was named.
 * Walking *within* the view (a folder row, a breadcrumb, ↑, a link inside the
 * open document) keeps the open file beside the list, as it always has.
 *
 * Every artifact lives in the one `artifacts` source, so with "keep the file
 * if it is in the same source" for links too, an artifact's Folder showed the
 * last artifact's file, and only closing it by hand reached the folder.
 */

/** A document open in the source browser's viewer. */
export interface OpenFile {
  source: string;
  path: string;
  /** The cited passage it was opened at, to scroll to and mark. */
  chunkId?: string | null;
  /** A section to open at (a Markdown link's `#fragment`). */
  anchor?: string | null;
  /** The cited text, when the citation names no chunk (a page web research read). */
  passage?: string | null;
  /** The document is still being indexed: wait for it rather than fail. */
  awaitIndex?: boolean;
}

/**
 * The source browser beside the chat: which folder it shows and which file is
 * open beside it. `source: null` is the level above every source.
 */
export interface BrowserState {
  open: boolean;
  source: string | null;
  path: string;
  file: OpenFile | null;
  /** Moves on every link into the view: the view clears its filter and scrolls to the target. */
  reveal?: number;
}

/** How a request reached the view: from elsewhere, or by walking inside it. */
export type BrowserNavigation = "link" | "within";

function nextReveal(browser: BrowserState, how: BrowserNavigation): number | undefined {
  return how === "link" ? (browser.reveal ?? 0) + 1 : browser.reveal;
}

/** The view open at a folder. Walking within keeps the open file while it is in the same source. */
export function browseFolder(
  browser: BrowserState,
  source: string | null,
  path: string,
  how: BrowserNavigation,
): BrowserState {
  const keep = how === "within" && browser.file !== null && browser.file.source === source;
  return { open: true, source, path, file: keep ? browser.file : null, reveal: nextReveal(browser, how) };
}

/** The view open at a file, its folder listed beside it. */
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
