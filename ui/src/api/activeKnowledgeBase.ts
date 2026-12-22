import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged } from "./client";
import { knowledgeBases, type KnowledgeBaseEntry } from "./knowledgeBases";

export function useActiveKnowledgeBase(): { id: string; entry: KnowledgeBaseEntry | undefined } {
  const [active, setActive] = useState(getActiveKnowledgeBase);
  useEffect(() => onKnowledgeBaseChanged(() => setActive(getActiveKnowledgeBase())), []);
  const list = useQuery({
    queryKey: ["knowledge-bases"],
    queryFn: knowledgeBases.list,
    staleTime: 30_000,
    retry: false,
  });
  const id = active || list.data?.configured || "";
  return { id, entry: list.data?.knowledge_bases.find((entry) => entry.id === id) };
}
