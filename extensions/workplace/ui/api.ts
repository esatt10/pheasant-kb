import { qs, request } from "@pheasant/ui/api/client";

export type Platform = "slack" | "teams";

export interface WorkplaceSettings {
  public_url: string;
  unbound_channels: "refuse" | "allow";
  direct_messages: boolean;
  save_source: string;
}

export interface WorkplaceStatus {
  settings: WorkplaceSettings;
  slack: { configured: { signing_secret: boolean; bot_token: boolean }; events_url: string };
  teams: { configured: { app_id: boolean; app_password: boolean }; messaging_url: string };
  bindings: number;
  links: number;
}

export interface Binding {
  platform: Platform;
  channel_id: string;
  label: string;
  knowledge_base: string;
  sources: string[];
  save_source: string | null;
  created_by: string;
  updated_at: string;
}

export interface Link {
  platform: Platform;
  team_id: string;
  user_id: string;
  user_name: string;
  principal: string;
  auth_method: string | null;
  created_by: string;
  created_at: string;
}

export interface Destination {
  platform: Platform;
  team_id: string;
  user_id: string;
  kinds: string[];
  quiet_start: string | null;
  quiet_end: string | null;
  tz: string | null;
}

export interface Delivery {
  principal: string;
  kinds: string[];
  destinations: Destination[];
  linked: Link[];
  recent: { notice_key: string; platform: Platform; kind: string; status: string; error: string | null; created_at: string; delivered_at: string | null }[];
}

export interface CodeInfo { platform: Platform; team_id: string; user_id: string; user_name: string; you: string }

const send = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });

export const workplaceApi = {
  status: () => request<WorkplaceStatus>("/workplace/status"),
  saveSettings: (body: Partial<WorkplaceSettings>) => request<WorkplaceSettings>("/workplace/settings", send("PUT", body)),
  bindings: () => request<{ bindings: Binding[] }>("/workplace/bindings"),
  bind: (body: { platform: Platform; channel_id: string; label?: string; knowledge_base?: string; sources: string[]; save_source?: string }) =>
    request<{ binding: Binding }>("/workplace/bindings", send("PUT", body)),
  unbind: (platform: Platform, channelId: string) =>
    request<{ removed: boolean }>(`/workplace/bindings${qs({ platform, channel_id: channelId })}`, { method: "DELETE" }),
  links: (everyone = false) => request<{ links: Link[] }>(`/workplace/links${qs({ everyone })}`),
  unlink: (link: Link) =>
    request<{ removed: boolean }>(
      `/workplace/links${qs({ platform: link.platform, team_id: link.team_id, user_id: link.user_id })}`, { method: "DELETE" }),
  describeCode: (code: string) => request<CodeInfo>(`/workplace/links/code${qs({ code })}`),
  claim: (code: string) => request<{ link: Link }>("/workplace/links/claim", send("POST", { code })),
  delivery: () => request<Delivery>("/workplace/delivery"),
  setDelivery: (body: { platform: Platform; kinds: string[]; quiet_start?: string; quiet_end?: string; tz?: string }) =>
    request<Delivery>("/workplace/delivery", send("PUT", body)),
};

export const PLATFORM_LABEL: Record<Platform, string> = { slack: "Slack", teams: "Microsoft Teams" };
export const KIND_LABEL: Record<string, string> = {
  watch_change: "A watched answer changed",
  watch_notice: "A watched artifact was removed or paused",
  gap_assigned: "A knowledge gap was assigned to me",
  prepared: "Something is ready for me",
};
