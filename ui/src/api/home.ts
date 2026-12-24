import { getActiveKnowledgeBase, request } from "./client";
import { knowledgeBases } from "./knowledgeBases";

export interface Home {
  id: string;
  name: string;
  configured: boolean;
}

export async function homeWhenServed(): Promise<Home | null> {
  const active = getActiveKnowledgeBase();
  if (!active) return null;
  const listed = await knowledgeBases.list();
  if (listed.knowledge_bases.find((entry) => entry.id === active)?.kind !== "served") return null;
  const mine = await request<{ knowledge_base: string | null; falls_back_to: string | null }>("/me/default-knowledge-base");
  const id = mine.knowledge_base ?? mine.falls_back_to ?? listed.configured;
  const name = listed.knowledge_bases.find((entry) => entry.id === id)?.name ?? id;
  return { id, name, configured: id === listed.configured };
}

export async function atHome<T>(run: (headers?: HeadersInit) => Promise<T>): Promise<T & { home: Home | null }> {
  const home = await homeWhenServed();
  const made = await run(home ? { "x-pheasant-knowledge-base": home.configured ? "" : home.id } : undefined);
  return { ...made, home };
}
