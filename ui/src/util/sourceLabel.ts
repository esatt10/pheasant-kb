import { getActiveKnowledgeBase } from "../api/client";

/**
 * A source's name as the knowledge base it belongs to says it.
 *
 * A pooled knowledge base's sources are stored as `<kb>~<name>`
 * (`registry/kb_names.py`). Inside that knowledge base the prefix only repeats
 * the name in the top bar, so it is shown as `<name>`; the full name stays
 * the value every request sends.
 */
export function sourceLabel(name: string, knowledgeBase: string = getActiveKnowledgeBase()): string {
  if (!knowledgeBase) return name;
  const prefix = `${knowledgeBase}~`;
  return name.startsWith(prefix) && name.length > prefix.length ? name.slice(prefix.length) : name;
}
