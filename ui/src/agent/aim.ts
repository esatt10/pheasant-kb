import { createContext, useCallback, useContext, useMemo } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getActiveKnowledgeBase, inBase, setActiveKnowledgeBase } from "../api/client";
import type { KnowledgeBaseEntry } from "../api/knowledgeBases";

export type AgentScope = "knowledge_base" | "workspace";

interface Aimed {
  scope: AgentScope;
  knowledgeBase?: string;
  session?: string;
}

export const Aim = createContext<Aimed>({ scope: "knowledge_base" });

export function useAim() {
  const { scope, knowledgeBase, session } = useContext(Aim);
  const client = useQueryClient();
  const at = useCallback(<T,>(run: () => T): T => inBase(knowledgeBase, run), [knowledgeBase]);
  const open = useCallback(
    (wanted: string | undefined = knowledgeBase) => {
      if (!wanted) return;
      const configured = client.getQueryData<{ configured: string; knowledge_bases: KnowledgeBaseEntry[] }>(["knowledge-bases"])?.configured;
      if ((getActiveKnowledgeBase() || configured) !== wanted) setActiveKnowledgeBase(wanted === configured ? null : wanted);
    },
    [client, knowledgeBase],
  );
  return useMemo(() => ({ scope, knowledgeBase, session, at, open }), [scope, knowledgeBase, session, at, open]);
}
