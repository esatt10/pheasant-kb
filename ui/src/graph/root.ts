import { getActiveKnowledgeBase } from "../api/client";

const ROOT_KEY = "pheasant.graph.root";

export function rememberedRoot(): string | null {
  const active = getActiveKnowledgeBase();
  if (active) return active;
  try {
    return localStorage.getItem(ROOT_KEY);
  } catch {
    return null;
  }
}

export function rememberRoot(id: string): void {
  if (getActiveKnowledgeBase()) return;
  try {
    localStorage.setItem(ROOT_KEY, id);
  } catch {
  }
}
