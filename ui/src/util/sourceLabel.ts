import { getActiveKnowledgeBase } from "../api/client";

export function sourceLabel(name: string, knowledgeBase: string = getActiveKnowledgeBase()): string {
  if (!knowledgeBase) return name;
  const prefix = `${knowledgeBase}~`;
  return name.startsWith(prefix) && name.length > prefix.length ? name.slice(prefix.length) : name;
}
