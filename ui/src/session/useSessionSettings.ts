import { useCallback, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { inBase, request } from "../api/client";
import { serviceErrorMessage } from "../components/form";
import { applied, type Changes, type SessionSettings } from "./settingsModel";

export type Place = "ask" | "agent";

export interface HeldSettings {
  held: SessionSettings | undefined;
  set: (changes: Changes) => void;
  problem: string | null;
}

export function useSessionSettings(id: string, place: Place, base?: string): HeldSettings {
  const client = useQueryClient();
  const key = ["agent-session-settings", place, base ?? "", id];
  const path = `/agent/sessions/${encodeURIComponent(id)}/settings`;
  const [problem, setProblem] = useState<string | null>(null);
  const saving = useRef<Promise<unknown>>(Promise.resolve());
  const waiting = useRef(0);
  const { data: held } = useQuery({
    queryKey: key,
    queryFn: () => inBase(base, () => request<SessionSettings>(path)),
    staleTime: 60_000,
    retry: false,
  });
  const set = useCallback(
    (changes: Changes) => {
      setProblem(null);
      void client.cancelQueries({ queryKey: key });
      client.setQueryData<SessionSettings>(key, (now) => now && applied(now, changes));
      waiting.current += 1;
      saving.current = saving.current
        .then(() =>
          inBase(base, () =>
            request<SessionSettings>(path, { method: "PUT", body: JSON.stringify({ settings: changes, place }) }),
          ),
        )
        .then(
          (now) => {
            if (waiting.current === 1) client.setQueryData(key, now);
          },
          (failure: unknown) => {
            setProblem(serviceErrorMessage(failure as Error));
            void client.invalidateQueries({ queryKey: key });
          },
        )
        .finally(() => {
          waiting.current -= 1;
        });
    },
    [client, id, place, base],
  );
  return { held, set, problem };
}
