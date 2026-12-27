import { useEffect } from "react";
import type { RefObject } from "react";

export { focusFromPassage } from "./passageFocus";

const HIGHLIGHT = "pheasant-cite";

const CAPTURE_HIGHLIGHT = "pheasant-capture";

const SPEECH_HIGHLIGHT = "pheasant-speech";

const SEPARATOR = "\u0000";

const KEPT = /[\p{L}\p{N}]/u;

const ANCHOR = 48;

export function normalizeForMatch(text: string): string {
  let out = "";
  for (const char of text) if (KEPT.test(char)) out += char.toLowerCase();
  return out;
}

const MAX_ANCHORS = 40;
const MAX_OCCURRENCES = 64;

export interface PassageMatch {
  start: number;
  end: number;
  score: number;
  anchors: number;
}

export function matchPassage(haystack: string, passage: string): PassageMatch | null {
  if (!passage || !haystack) return null;
  const exact = haystack.indexOf(passage);
  if (exact >= 0 && haystack.indexOf(passage, exact + 1) < 0) {
    return { start: exact, end: exact + passage.length, score: 1, anchors: 1 };
  }
  if (passage.length < ANCHOR) {
    return exact >= 0 ? { start: exact, end: exact + passage.length, score: 1, anchors: 1 } : null;
  }

  const offsets: number[] = [];
  const last = passage.length - ANCHOR;
  const step = Math.max(Math.floor(ANCHOR / 2), Math.ceil(last / (MAX_ANCHORS - 1)));
  for (let offset = 0; offset < last; offset += step) offsets.push(offset);
  offsets.push(last);

  const votes: { start: number; anchor: number; at: number }[] = [];
  offsets.forEach((offset, anchor) => {
    const needle = passage.slice(offset, offset + ANCHOR);
    let count = 0;
    for (let at = haystack.indexOf(needle); at >= 0 && count < MAX_OCCURRENCES; at = haystack.indexOf(needle, at + 1)) {
      votes.push({ start: at - offset, anchor, at });
      count += 1;
    }
  });
  if (!votes.length) return null;
  votes.sort((a, b) => a.start - b.start);

  const width = Math.max(ANCHOR, Math.floor(passage.length / 4));
  let best: { from: number; to: number; score: number } | null = null;
  const inWindow = new Map<number, number>();
  for (let from = 0, to = 0; from < votes.length; from += 1) {
    while (to < votes.length && votes[to].start - votes[from].start <= width) {
      inWindow.set(votes[to].anchor, (inWindow.get(votes[to].anchor) ?? 0) + 1);
      to += 1;
    }
    if (!best || inWindow.size > best.score) best = { from, to, score: inWindow.size };
    const leaving = votes[from].anchor;
    const left = (inWindow.get(leaving) ?? 1) - 1;
    if (left) inWindow.set(leaving, left);
    else inWindow.delete(leaving);
  }
  if (!best) return null;
  const cluster = votes.slice(best.from, best.to);
  const first = cluster.reduce((a, b) => (b.anchor < a.anchor || (b.anchor === a.anchor && b.at < a.at) ? b : a));
  const final = cluster.reduce((a, b) => (b.anchor > a.anchor || (b.anchor === a.anchor && b.at > a.at) ? b : a));
  let start = first.at;
  for (let p = offsets[first.anchor] - 1; p >= 0 && start > 0 && haystack[start - 1] === passage[p]; p -= 1) start -= 1;
  let end = final.at + ANCHOR;
  for (
    let p = offsets[final.anchor] + ANCHOR;
    p < passage.length && end < haystack.length && haystack[end] === passage[p];
    p += 1
  )
    end += 1;
  return { start, end, score: best.score, anchors: offsets.length };
}

export function locatePassage(haystack: string, passage: string): [number, number] | null {
  const match = matchPassage(haystack, passage);
  return match ? [match.start, match.end] : null;
}

export function passageText(
  text: string,
  focus: { start_line?: number | null; end_line?: number | null; excerpt?: string } | null,
): string | null {
  if (!focus) return null;
  if (text && focus.start_line && focus.end_line && focus.end_line >= focus.start_line) {
    const lines = text.split("\n").slice(focus.start_line - 1, focus.end_line);
    const joined = lines.join("\n").trim();
    if (joined) return joined;
  }
  return focus.excerpt?.trim() || null;
}

interface Mapped {
  text: string;
  nodes: Text[];
  offsets: number[];
}

function mapTextNodes(root: Node): Mapped {
  const nodes: Text[] = [];
  const offsets: number[] = [];
  let text = "";
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) =>
      node.parentElement?.closest("[data-passage-skip]") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  });
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    const value = node.data;
    let index = 0;
    for (const char of value) {
      if (KEPT.test(char)) {
        const lowered = char.toLowerCase();
        for (let i = 0; i < lowered.length; i += 1) {
          text += lowered[i];
          nodes.push(node);
          offsets.push(index);
        }
      }
      index += char.length;
    }
  }
  return { text, nodes, offsets };
}

function supported(): boolean {
  return typeof CSS !== "undefined" && "highlights" in CSS && typeof Highlight !== "undefined";
}

export function clearPassageHighlight() {
  if (supported()) CSS.highlights.delete(HIGHLIGHT);
}

export function highlightPassage(root: Element, passage: string, scroll: boolean): boolean {
  if (!supported()) return false;
  const needle = normalizeForMatch(passage);
  const mapped = mapTextNodes(root);
  const span = locatePassage(mapped.text, needle);
  if (!span) {
    CSS.highlights.delete(HIGHLIGHT);
    return false;
  }
  const [start, end] = span;
  CSS.highlights.set(HIGHLIGHT, new Highlight(...rangesFor(mapped, start, end)));
  if (scroll) mapped.nodes[start].parentElement?.scrollIntoView({ block: "center" });
  return true;
}

export function markSpoken(root: Element, sentence: string): boolean {
  if (!supported()) return false;
  const mapped = mapTextNodes(root);
  const span = locatePassage(mapped.text, normalizeForMatch(sentence));
  if (!span) {
    CSS.highlights.delete(SPEECH_HIGHLIGHT);
    return false;
  }
  CSS.highlights.set(SPEECH_HIGHLIGHT, new Highlight(...rangesFor(mapped, span[0], span[1])));
  mapped.nodes[span[0]].parentElement?.scrollIntoView({ block: "nearest" });
  return true;
}

export function clearSpoken() {
  if (supported()) CSS.highlights.delete(SPEECH_HIGHLIGHT);
}

function rangesFor(mapped: Mapped, start: number, end: number): Range[] {
  const ranges: Range[] = [];
  for (let i = start; i < end; ) {
    const node = mapped.nodes[i];
    let j = i;
    while (j + 1 < end && mapped.nodes[j + 1] === node) j += 1;
    const lastOffset = mapped.offsets[j];
    const tail = node.data.codePointAt(lastOffset) ?? 0;
    const range = document.createRange();
    range.setStart(node, mapped.offsets[i]);
    range.setEnd(node, lastOffset + (tail > 0xffff ? 2 : 1));
    ranges.push(range);
    i = j + 1;
  }
  return ranges;
}

export function highlightCapturePassages(root: Element, passages: readonly string[]): boolean {
  if (!supported()) return false;
  const mapped = mapTextNodes(root);
  const ranges: Range[] = [];
  for (const passage of passages) {
    const span = locatePassage(mapped.text, normalizeForMatch(passage));
    if (span) ranges.push(...rangesFor(mapped, span[0], span[1]));
  }
  if (ranges.length === 0) {
    CSS.highlights.delete(CAPTURE_HIGHLIGHT);
    return false;
  }
  CSS.highlights.set(CAPTURE_HIGHLIGHT, new Highlight(...ranges));
  return true;
}

export function clearCaptureHighlight() {
  if (supported()) CSS.highlights.delete(CAPTURE_HIGHLIGHT);
}

export function useCaptureHighlights(rootRef: RefObject<HTMLElement>, passages: readonly string[] | null | undefined, key: string) {
  const joined = passages?.join(SEPARATOR) ?? "";
  useEffect(() => {
    const root = rootRef.current;
    if (!root || !joined || !supported()) return;
    const list = joined.split(SEPARATOR);
    let frame = 0;
    const apply = () => {
      frame = 0;
      highlightCapturePassages(root, list);
    };
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(apply);
    };
    schedule();
    const observer = new MutationObserver(schedule);
    observer.observe(root, { childList: true, subtree: true, characterData: true });
    return () => {
      observer.disconnect();
      if (frame) window.cancelAnimationFrame(frame);
      clearCaptureHighlight();
    };
  }, [rootRef, joined, key]);
}

export function usePassageHighlight(rootRef: RefObject<HTMLElement>, passage: string | null, key: string) {
  useEffect(() => {
    const root = rootRef.current;
    if (!root || !passage || !supported()) return;
    let scrolled = false;
    let frame = 0;
    const apply = () => {
      frame = 0;
      if (highlightPassage(root, passage, !scrolled)) scrolled = true;
    };
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(apply);
    };
    schedule();
    const observer = new MutationObserver(schedule);
    observer.observe(root, { childList: true, subtree: true, characterData: true });
    return () => {
      observer.disconnect();
      if (frame) window.cancelAnimationFrame(frame);
      clearPassageHighlight();
    };
  }, [rootRef, passage, key]);
}
