import { stripFormFields } from "./clean.mjs";
import { quote } from "./selectors.mjs";

export function selectionOf(doc, win) {
  const selection = win.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return null;
  const range = selection.getRangeAt(0);
  const exact = range.toString();
  if (!exact.trim()) return null;
  const before = doc.createRange();
  before.selectNodeContents(doc.body);
  before.setEnd(range.startContainer, range.startOffset);
  const after = doc.createRange();
  after.selectNodeContents(doc.body);
  after.setStart(range.endContainer, range.endOffset);
  return quote(exact, before.toString(), after.toString());
}

export function capturePage(doc, win) {
  const copy = doc.documentElement.cloneNode(true);
  stripFormFields(copy);
  return {
    url: win.location.href,
    title: doc.title || "",
    html: `<!doctype html>\n${copy.outerHTML}`,
    highlight: selectionOf(doc, win),
  };
}

