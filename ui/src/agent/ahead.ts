import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, inBase } from "../api/client";
import { foundIn, settledWords } from "./aheadModel";

const PAUSE = 300;

export function useAhead(draft: string, knowledgeBase: string, busy: boolean) {
  const words = settledWords(draft);
  const [paused, setPaused] = useState("");
  useEffect(() => {
    if (!words || busy) return setPaused("");
    const timer = window.setTimeout(() => setPaused(words), PAUSE);
    return () => window.clearTimeout(timer);
  }, [words, busy]);
  const asked = paused === words && !busy ? paused : "";
  const held = useQuery({
    queryKey: ["agent-ahead", knowledgeBase, asked],
    queryFn: ({ signal }) => inBase(knowledgeBase, () => api.searchAhead(asked, signal).then((held) => foundIn(held.results))),
    enabled: Boolean(asked && knowledgeBase),
    staleTime: 60_000,
    retry: false,
  });
  return asked ? (held.data ?? null) : null;
}
