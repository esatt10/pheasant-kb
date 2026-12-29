import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { request } from "../api/client";
import type { AdminSetting, AdminSettings } from "./settingsModel";

const KEY = "admin-settings";

export interface Change {
  setting: AdminSetting;
  value?: unknown;
  locked?: boolean;
}

export function useAdminSettings(knowledgeBase: string | null, query = "") {
  return useQuery({
    queryKey: [KEY, knowledgeBase, query],
    queryFn: () =>
      request<AdminSettings>(`/admin/settings${query ? `?q=${encodeURIComponent(query)}` : ""}`, {
        headers: { "x-pheasant-knowledge-base": knowledgeBase ?? "" },
      }),
    placeholderData: keepPreviousData,
  });
}

export function useChange(knowledgeBase: string | null) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ setting, ...given }: Change) =>
      request<AdminSetting>("/admin/settings", {
        method: "PUT",
        headers: { "x-pheasant-knowledge-base": setting.per_knowledge_base ? (knowledgeBase ?? "") : "" },
        body: JSON.stringify({ name: setting.name, ...given }),
      }),
    onSuccess: () => {
      for (const key of [KEY, "admin-needs", "agent-session-settings", "web-research", "web-search-workspace", "answer-reuse", "region-controls", "setting-scopes", "guard-policy", "models"])
        void client.invalidateQueries({ queryKey: [key] });
    },
  });
}

export interface Need {
  name: string;
  says: string;
  link: string;
  urgent: boolean;
}

export function useNeeds() {
  return useQuery({
    queryKey: ["admin-needs"],
    queryFn: () => request<{ needs: Need[]; unread: string[] }>("/admin/needs"),
    staleTime: 60_000,
    retry: false,
  });
}
